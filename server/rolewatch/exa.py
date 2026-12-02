"""Discover openings across the web and verify each against its posting before screening."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import os
import re
from time import monotonic
from urllib.parse import unquote, urlsplit, urlunsplit

from psycopg.types.json import Jsonb

from .collector import (DETAIL_BOARDS, PUBLIC_JOB_DOMAINS, PartialBoardRead, _fetch_json, _opening_path,
                        _parts, ats_lead, collect, collect_boards, greenhouse_embed_url, posting_key)
from .config import DISCOVERY_MAX_INSPECTIONS, model_configured
from .criteria import criteria_from
from .exa_client import ContentsError, ExaError as SearchError, get_live_pages, post
from .web_postings import employer_brand, public_url, registrable_domain, verify_pages
from .store import (db, digest, ingest_posting, lead_suppression,
                    posting_id, profile_data, record_presence)
from .telemetry import failure_reason, source_failure_category

RESULTS_PER_QUERY = 25
_HN_API = "https://hacker-news.firebaseio.com/v0"
_PAGE_INSPECTIONS = "agent:pages"


def _canonical_ats_url(parts):
    host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else parts.hostname
    return greenhouse_embed_url(parts) or urlunsplit(("https", host, _opening_path(parts), "", ""))


def search(query: str, *, open_web=False, limit=RESULTS_PER_QUERY,
           residence=None, site=None) -> list[dict]:
    """Search supported job boards, the open web, or an observed employer host."""
    payload = {"query": query, "type": "auto", "numResults": limit,
               "contents": {"highlights": True}}
    if site:
        payload["includeDomains"] = [site]
    elif not open_web:
        payload["includeDomains"] = PUBLIC_JOB_DOMAINS
        if residence:
            payload["userLocation"] = residence
    result = post("search", payload)
    leads = {}
    for item in result["results"][:payload["numResults"]]:
        parts = _parts(item.get("url")) if isinstance(item, dict) else None
        if not parts or (site and parts.hostname.removeprefix("www.") != site):
            continue
        lead = ats_lead(item["url"])
        if lead:
            url = _canonical_ats_url(parts)
            source, req = lead
            key = posting_key(source["kind"], source["url"], req)
        elif (open_web or site) and (url := public_url(item["url"])):
            key = url
        else:
            continue
        if key in leads:
            continue
        highlights = item.get("highlights")
        excerpt = next((value for value in highlights if isinstance(value, str) and value.strip()), "") if isinstance(highlights, list) else ""
        leads[key] = {"url": url, "title": str(item.get("title") or url)[:300], "highlight": excerpt[:650]}
    return list(leads.values())


def _publisher_sources(company):
    """Find websites explicitly listed by independent company profiles."""
    result = post("search", {
        "query": f'"{company}" official company website', "type": "auto", "numResults": 4,
        "includeDomains": ["en.wikipedia.org", "sacra.com"], "contents": {"text": {"maxCharacters": 6000}},
    }, ContentsError)
    sources = {}
    brand = employer_brand(company)
    for article in result["results"][:4]:
        if not isinstance(article, dict) or not (source := public_url(article.get("url"))):
            continue
        parts = urlsplit(source)
        title = str(article.get("title") or "")
        text = article.get("text")
        if parts.query or not isinstance(text, str):
            continue
        if parts.hostname == "en.wikipedia.org" and parts.path.startswith("/wiki/") and ":" not in unquote(parts.path):
            title = title.partition(" (")[0]
            field = re.search(r"^\|[ \t]*Website[ \t]*\|[ \t]*(\S+)[ \t]*\|[ \t]*$", text, re.M)
        elif parts.hostname == "sacra.com" and re.fullmatch(r"/c/[^/]+/(?:reports/|filings/)?", parts.path):
            title = (title.removesuffix(" | Sacra").removesuffix(" revenue, valuation & funding")
                     .removesuffix(" Reports").removesuffix(" Filings"))
            field = re.search(r"^[ \t]*Website[ \t]*\n\s*(\S+)[ \t]*$", text, re.M)
        else:
            continue
        if field and employer_brand(title) == brand:
            address = field[1].removeprefix("https://").removeprefix("http://")
            domain = registrable_domain(public_url("https://" + address))
            if domain and domain != registrable_domain(source):
                sources.setdefault(domain, source)
    return sources


def hacker_news(previous_ids):
    ids = _fetch_json(_HN_API + "/jobstories.json")
    if not isinstance(ids, list) or not all(type(item) is int and item > 0 for item in ids):
        raise ValueError("Invalid Hacker News jobs feed")
    fresh = [item for item in dict.fromkeys(ids) if item not in previous_ids]
    with ThreadPoolExecutor(max_workers=4) as pool:
        stories = list(pool.map(lambda item: _fetch_json(f"{_HN_API}/item/{item}.json"), fresh))
    use_web = bool(os.getenv("EXA_API_KEY", "").strip()) and model_configured()
    leads = []
    for story in stories:
        if (isinstance(story, dict) and story.get("type") == "job" and not story.get("dead")
                and not story.get("deleted") and (url := public_url(story.get("url")))
                and (ats_lead(url) or use_web)):
            leads.append({"url": url, "title": str(story.get("title") or "")[:300],
                          "highlight": "", "hn_id": story["id"]})
    return ids, len(fresh), leads


def jobgether_employer_leads(offer):
    """Search for employer pages and leave title and employer matching to the agent."""
    title, company = offer["title"], offer["company"]
    hits = search(f"{title} at {company} exact employer job posting", open_web=True, limit=6)
    leads = []
    for hit in hits:
        host = urlsplit(hit["url"]).hostname or ""
        native = ats_lead(hit["url"])
        if host == "jobgether.com" or host.endswith(".jobgether.com") or (
                native and employer_brand(native[0]["name"]) == "jobgether"):
            continue
        highlight = f'Jobgether lead: {title} at {company}. Search excerpt: {hit.get("highlight", "")}'
        leads.append({**hit, "highlight": highlight[:650], "needs_offer_match": True})
    return leads


def _save_leads(conn, run_id, query, leads, *, from_agent=False):
    for lead in leads:
        board, requisition = ats_lead(lead["url"]) or (None, None)
        suppressed = lead_suppression(conn, lead["url"], board["name"] if board else "")
        state = "excluded" if suppressed else "pending"
        if not suppressed and not board and lead.get("hn_id") is not None:
            state = "candidate"
        if from_agent and not suppressed:
            native = "ats:" + posting_key(board["kind"], board["url"], requisition).casefold() if board else None
            known = conn.execute("""SELECT 1 FROM jobs j WHERE j.duplicate_of IS NULL
                AND (j.url=%s OR j.identity_keys @> ARRAY[%s]::text[] OR EXISTS (
                    SELECT FROM discovery_leads prior WHERE prior.url=%s AND prior.job_id=j.id))
                AND (j.status<>'Not applied yet' OR EXISTS (
                    SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)) LIMIT 1""",
                (lead["url"], native, lead["url"])).fetchone()
            if known:
                state = "known"
            elif not board or lead.get("needs_offer_match"):
                state = "candidate"
        conn.execute(
            """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,hn_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id,url) DO UPDATE SET state='pending'
               WHERE discovery_leads.state='candidate' AND excluded.state='pending'""",
            (run_id, lead["url"], lead["title"], lead["highlight"], query,
             Jsonb(board) if board else None, requisition, state, lead.get("hn_id")),
        )


def _update_seen(conn, run_id):
    conn.execute(
        """UPDATE runs SET
           seen=(SELECT COALESCE(sum((x->>'seen')::int),0) FROM jsonb_array_elements(sources) x
                 WHERE x->>'id' NOT LIKE 'agent:%%' AND x->>'id' NOT LIKE 'exa:%%'
                   AND x->>'id' NOT IN ('hn:jobs','jobgether:jobs'))+
                (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
           WHERE id=%s""", (run_id, run_id),
    )


def _save_discovery(conn, run_id, receipts, receipt, leads, *, from_agent=False):
    receipts.append(receipt)
    _save_leads(conn, run_id, receipt["id"] if from_agent else receipt["name"], leads, from_agent=from_agent)
    conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
    _update_seen(conn, run_id)


def remaining_inspections(receipts, limit):
    return max(0, limit - sum(receipt.get("inspected", 0) for receipt in receipts))


def verify_leads(run_id, stop_failure=None, *, urls=None, include_boards=True,
                 receipts=None, inspection_limit=DISCOVERY_MAX_INSPECTIONS, deadline=None):
    with db() as conn:
        web_leads = conn.execute(
            """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending' AND board IS NULL
                AND (%s::text[] IS NULL OR url=ANY(%s::text[]))""", (run_id, urls, urls),
        ).fetchall()
        if web_leads and receipts is None:
            receipts = conn.execute("SELECT sources FROM runs WHERE id=%s", (run_id,)).fetchone()["sources"]
        criteria = criteria_from(profile_data(conn)) if web_leads else None
    stopped = _verify_web_leads(run_id, criteria, web_leads, stop_failure,
                                receipts, inspection_limit, deadline) if web_leads else None
    if include_boards:
        with db() as conn:
            board_leads = conn.execute(
                """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending' AND board IS NOT NULL
                    AND (%s::text[] IS NULL OR url=ANY(%s::text[]))""",
                (run_id, urls, urls),
            ).fetchall()
            sources = {row["url"]: row for row in conn.execute(
                "SELECT id,name,kind,url,watched FROM sources",
            )} if board_leads else {}
        by_board = defaultdict(list)
        for lead in board_leads:
            by_board[lead["board"]["url"]].append(lead)
        if by_board:
            _verify_boards(run_id, sources, by_board)
    return stopped


def _verify_boards(run_id, sources, by_board):
    checks = []
    for board_url, leads in by_board.items():
        board = sources.get(board_url) or {**leads[0]["board"], "id": digest(board_url)[:20]}
        if not board.get("watched", True):
            with db() as conn:
                _record_removed_board(conn, run_id, leads)
            continue
        kwargs = {"exact_urls": [lead["url"] for lead in leads]} if board["kind"] in DETAIL_BOARDS else {}
        checks.append((board, kwargs))
    for board, _, postings, failure in collect_boards(checks, collect):
        if failure is not None and not isinstance(failure, (PartialBoardRead, ValueError, OSError)):
            raise failure
        _record_board_results(run_id, board, by_board[board["url"]], postings, failure=failure)


def _record_removed_board(conn, run_id, leads):
    conn.execute("""UPDATE discovery_leads SET state='unverified',error='This board was removed from watched companies.'
                    WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                 (run_id, [lead["url"] for lead in leads]))


def _record_board_results(run_id, board, leads, postings, *, failure):
    posted = {}
    # Only a complete read can establish that the original link was missing.
    listed_urls = {posting["url"] for posting in postings} if failure is None else None
    for posting in postings:
        # Use both the documented raw requisition ID and its public ATS URL.
        raw_id = posting["raw"].get("id") or posting["raw"].get("shortcode")
        if raw_id is not None:
            posted[str(raw_id).lower()] = posting
        public = ats_lead(posting["url"])
        if public and public[0]["url"] == board["url"]:
            posted[public[1]] = posting
    with db() as conn:
        # Serialize this presence update with removal of a watched board during a read.
        watched = conn.execute("SELECT watched FROM sources WHERE id=%s FOR UPDATE", (board["id"],)).fetchone()
        if watched and not watched["watched"]:
            _record_removed_board(conn, run_id, leads)
            return
        profile = profile_data(conn, lock=True)
        missing = {lead["requisition"] for lead in leads} - posted.keys()
        if missing:
            if failure is None:
                _record_board_absences(conn, board, missing)
            else:
                conn.execute("""UPDATE discovery_leads SET state='board_unavailable',error=%s,failure_category=%s
                                WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                             (str(failure)[:200], source_failure_category(failure_reason(failure)), run_id,
                              [lead["url"] for lead in leads if lead["requisition"] in missing]))
        count = 0
        for lead in leads:
            posting = posted.get(lead["requisition"])
            if posting is None and failure is not None:
                continue
            error = None if posting else "The opening was not listed on the employer board."
            count += _record_result(conn, run_id, profile, lead["url"], posting, board["id"], "not_listed",
                                    error=error, listed_urls=listed_urls)
        conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (count, run_id))


def _record_board_absences(conn, board, missing):
    keys = [posting_key(board["kind"], board["url"], req) for req in missing]
    rows = conn.execute("""SELECT j.id,j.url,
        (j.id=ANY(%s) OR j.identity_keys && %s OR EXISTS (
            SELECT FROM discovery_leads prior WHERE prior.job_id=j.id
            AND prior.board->>'url'=%s AND prior.requisition=ANY(%s))) AS linked
        FROM job_sources s JOIN jobs j ON s.job_id=j.id WHERE s.source_id=%s AND s.on_board""",
        ([posting_id({"key": key}) for key in keys], ["ats:" + key.casefold() for key in keys],
         board["url"], list(missing), board["id"]))
    absent = []
    for job in rows:
        # The current link wins when a live repost replaced the original requisition.
        current = ats_lead(job["url"])
        if current and current[0]["url"] == board["url"]:
            if current[1] in missing:
                absent.append(job["id"])
        elif job["linked"]:
            absent.append(job["id"])
    if absent:
        conn.execute("UPDATE job_sources SET on_board=false WHERE source_id=%s AND job_id=ANY(%s)",
                     (board["id"], absent))


def _record_result(conn, run_id, profile, url, posting, source_id, state, *, error=None, listed_urls=None):
    """Persist a verified lead and its presence in the same transaction."""
    job_id, queued = None, False
    if posting:
        job_id, queued, state = ingest_posting(conn, posting, profile, run_id,
                                               listed_urls=listed_urls)
        if job_id:
            record_presence(conn, source_id, [job_id])
            redirects = posting["raw"].get("redirects", []) if posting["key"].startswith("web:") else []
            if redirects:
                conn.execute("UPDATE job_sources SET on_board=false WHERE job_id=%s AND source_id=ANY(%s)",
                             (job_id, ["web:" + digest(url)[:20] for url in redirects]))
        if state == "tracked":
            state = "known"
    conn.execute("""UPDATE discovery_leads SET state=%s,job_id=%s,error=%s
                    WHERE run_id=%s AND url=%s""",
                 (state, job_id, error, run_id, url))
    return queued


def _verify_web_leads(run_id, criteria, leads, stop_failure, receipts, inspection_limit, deadline):
    page_receipt = next((r for r in receipts if r["id"] == _PAGE_INSPECTIONS), None)
    site_searches = [search for receipt in receipts for search in receipt.get("searches", [])
                     if search.get("source_url")]
    brief = {key: criteria[key] for key in ("titles", "skills", "avoid", "residence", "preferred_employers")}
    references = {}
    # Commit each batch atomically so a restarted run only revisits pending leads.
    handled = set()
    for start in range(0, len(leads), 10):
        batch = [lead for lead in leads[start:start + 10] if lead["url"] not in handled]
        if not batch:
            continue
        follow_failure = None

        def reserve_inspections(count):
            nonlocal page_receipt
            count = min(count, remaining_inspections(receipts, inspection_limit))
            if not count or follow_failure or (deadline is not None and monotonic() >= deadline):
                return 0
            if page_receipt is None:
                page_receipt = {"id": _PAGE_INSPECTIONS, "name": "Employer verification",
                                "state": "ok", "seen": 0, "inspected": 0}
                receipts.append(page_receipt)
            # Debit the run before the provider call so retries share the same budget.
            page_receipt["inspected"] += count
            with db() as conn:
                conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
            return count

        def fetch_links(targets):
            nonlocal follow_failure
            if not (count := reserve_inspections(len(targets))):
                return {}
            try:
                return get_live_pages(targets[:count])
            except ContentsError as exc:
                follow_failure = exc
                return {}

        def confirm_publisher(company, homepage):
            nonlocal follow_failure
            key = employer_brand(company)
            if key not in references and reserve_inspections(1):
                try:
                    references[key] = _publisher_sources(company)
                except ContentsError as exc:
                    follow_failure = exc
            return references.get(key, {}).get(registrable_domain(homepage))

        try:
            if stop_failure:
                raise ContentsError(stop_failure["error"], stop=True)
            pages = get_live_pages([lead["url"] for lead in batch])
            missing = {url for url, page in pages.items() if page is None}
            if missing:
                # An exact HTTP absence is conclusive even if the model fails on another page.
                with db() as conn:
                    for lead in batch:
                        if (url := lead["url"]) in missing:
                            presence = "web:" + digest(url)[:20]
                            record_presence(conn, presence, [], complete=True)
                            _record_result(conn, run_id, None, url, None, presence, "not_listed",
                                           error="The posting returned HTTP 404 or 410.")
                batch = [lead for lead in batch if lead["url"] not in missing]
                if not batch:
                    continue
            live = {url: page for url, page in pages.items() if page is not None}
            hosts = {urlsplit(url).hostname.removeprefix("www.") for url in live}
            evidence = [search["source_url"] for search in site_searches if search["domains"][0] in hosts]
            findings = verify_pages(live, confirm_publisher=confirm_publisher, fetch=fetch_links,
                                    evidence=evidence, brief=brief)
        except Exception as exc:
            if _record_web_failure(run_id, exc, batch, leads[start + 10:], stop_failure=stop_failure):
                return str(exc)[:200]
            continue

        with db() as conn:
            if follow_failure:
                page_receipt.update(state="partial", error=str(follow_failure)[:200],
                                    category=source_failure_category(failure_reason(follow_failure)))
                conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
            profile = profile_data(conn, lock=True)
            queued = 0
            original = [lead["url"] for lead in batch]
            board_urls = {_canonical_ats_url(urlsplit(url)) for url in findings.boards}
            publisher_pages = {link["from"] for posting in findings.postings.values()
                               for link in posting["raw"]["publisher"]["links"]}
            _save_leads(conn, run_id, "Employer page links", [
                {"url": url, "title": url, "highlight": ""} for url in sorted(board_urls)
            ] + [
                {"url": url, "title": posting["title"], "highlight": ""}
                for url, posting in findings.postings.items() if url not in original
            ])
            for url in dict.fromkeys([*original, *findings.postings]):
                if url not in original and not conn.execute(
                    "SELECT 1 FROM discovery_leads WHERE run_id=%s AND url=%s AND state='pending'",
                    (run_id, url),
                ).fetchone():
                    continue
                posting = findings.postings.get(url)
                presence = "web:" + digest(url)[:20]
                closed = url in findings.closures
                target = findings.redirects.get(url, url)
                if closed:
                    record_presence(conn, presence, [], complete=True)
                    if target != url and target in findings.closures:
                        record_presence(conn, "web:" + digest(target)[:20], [], complete=True)
                    state, reason = "not_listed", findings.closures[url]
                elif not posting and (target in publisher_pages or target in findings.postings or target in findings.boards):
                    state, reason = "resolved", None
                elif follow_failure and not posting:
                    continue
                else:
                    state = "unverified"
                    reason = ("Page did not establish a live opening with an independently confirmed employer website."
                              if url in pages else "Fresh page content was unavailable.") if not posting else None
                queued += _record_result(conn, run_id, profile, url, posting, presence, state, error=reason)
                handled.add(url)
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (queued, run_id))
            if findings.postings.keys() - original or board_urls:
                _update_seen(conn, run_id)
        if follow_failure and _record_web_failure(run_id, follow_failure, batch, leads[start + 10:]):
            return str(follow_failure)[:200]


def _record_web_failure(run_id, exc, batch, remaining, *, stop_failure=None):
    stop = isinstance(exc, ContentsError) and exc.stop
    failed = [*batch, *remaining] if stop else batch
    category = stop_failure.get("category", "failed") if stop_failure else source_failure_category(failure_reason(exc))
    with db() as conn:
        conn.execute("""UPDATE discovery_leads SET state='board_unavailable',error=%s,failure_category=%s
                        WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                     (str(exc)[:200], category, run_id, [lead["url"] for lead in failed]))
    return stop
