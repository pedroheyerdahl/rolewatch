"""Build private verification datasets from a local hosted snapshot."""
import argparse
import fcntl
import json
from collections import Counter, defaultdict
from contextlib import nullcontext
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from functools import partial
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import UUID

from psycopg.conninfo import conninfo_to_dict

from ... import config, discovery_leads, preferred, store, web_postings
from ...boards import DETAIL_BOARDS, ats_lead, is_jobgether_repost_board, watchable_board
from ...boards.common import host_of, registrable_domain
from ...collector import collect, collect_boards, match_board_requisitions
from ...criteria import criteria_from, stage_brief
from ...exa_client import ContentsResponseTooLarge, ExaError, get_live_pages
from ...paid_usage import provider_observer
from ..recordings import CaseCalls, CaseStopped, Recorder
from .page_reader import opening


PAGE_SAMPLE_SIZE = 40
MIN_READABLE_LEADS = 25
MIN_OFFER_LEADS = 8
PRIVATE_EVAL_DIR = Path(__file__).resolve().parents[4] / "data" / "evals"
LEADS = """
    WITH indexes AS (
        SELECT search->>'source_url' AS url FROM run_steps, jsonb_array_elements(payload->'searches') AS search
        WHERE starts_with(step_id, 'agent:step:') AND search ? 'source_url'
        UNION
        SELECT link->>'from' AS url FROM jobs, jsonb_array_elements(posting#>'{raw,publisher,links}') AS link
        WHERE link->>'from' <> posting#>>'{raw,publisher,homepage}'
    )
    SELECT DISTINCT ON (l.url) l.url,l.title,l.highlight,l.board,l.state,l.error,
           COALESCE(l.highlight LIKE 'Jobgether lead: %', false) AS needs_offer_match, j.posting,
           l.run_id, i.url IS NOT NULL OR bool_or(l.state = 'resolved') OVER (PARTITION BY l.url) AS index_or_referral
    FROM discovery_leads l
    JOIN runs r ON r.id=l.run_id
    LEFT JOIN jobs j ON j.id=l.job_id
    LEFT JOIN indexes i ON i.url=l.url
    ORDER BY l.url, needs_offer_match DESC, r.created_at DESC, r.id DESC
"""


def build_main(target, build, *, default_max_usd):
    parser = argparse.ArgumentParser(description=f"Build the private {target} dataset from a local restore.")
    parser.add_argument("--build", type=Path, required=True, metavar="DIR")
    parser.add_argument("--workspace", type=UUID)
    parser.add_argument("--cache", type=Path, default=PRIVATE_EVAL_DIR / "3e-cache", metavar="DIR")
    parser.add_argument("--max-usd", default=default_max_usd, help="Spend limit for this invocation.")
    parser.add_argument("--max-calls", type=int)
    args = parser.parse_args()
    try:
        args.max_usd = Decimal(args.max_usd)
    except InvalidOperation:
        parser.error("--max-usd must be a dollar amount.")
    if not args.max_usd.is_finite() or not 0 <= args.max_usd <= 4:
        parser.error("--max-usd must be between 0 and 4.")
    if args.max_calls is not None and args.max_calls < 1:
        parser.error("--max-calls must be positive.")
    try:
        print(json.dumps(build_dataset(target, args, build), indent=2))
    except (OSError, ValueError, CaseStopped) as exc:
        parser.error(str(exc))


def build_dataset(target, args, build):
    database = conninfo_to_dict(store.database_url())
    if database.get("host") not in {"localhost", "127.0.0.1", "::1"} or database.get("hostaddr"):
        raise ValueError("--build requires a local restored database.")
    if not config.model_configured() or not config.exa_configured():
        raise ValueError("Configure the capped OpenAI and Exa evaluation keys.")
    destination, cache = args.build.resolve(), args.cache.resolve()
    if not all(path.is_relative_to(PRIVATE_EVAL_DIR) for path in (destination, cache)):
        raise ValueError("Store private datasets and caches under data/evals/.")
    if destination == PRIVATE_EVAL_DIR or cache.is_relative_to(destination):
        raise ValueError("Build into a subdirectory and put the replay cache outside the dataset destination.")
    PRIVATE_EVAL_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Both builders can write the shared replay cache. Closing the handle releases the lock on interruption.
    with (PRIVATE_EVAL_DIR / ".3e-build.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("A private verification dataset is already being built.") from exc
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise ValueError("The destination already exists and is not empty. Use a new dataset path.")
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        workspace = store.replay_workspace_id(args.workspace)
        recorder = Recorder("cache", cache, max_usd=args.max_usd, max_calls=args.max_calls)
        token = provider_observer.set(partial(recorder.observe, CaseCalls(target)))
        try:
            data, summary = build(workspace)
            Recorder.save(cache / "recording.json", {"shared_replies": True, "providers": ["openai", "exa"]})
            with TemporaryDirectory(dir=destination.parent, prefix=".verification-") as directory:
                staged = Path(directory)
                if review := data.pop("review", None):
                    Recorder.save(staged / "review.json", review, indent=2)
                    summary["review"] = str(args.build / "review.json")
                Recorder.save(staged / "cases.json", data)
                staged.rename(destination)
            return summary | {"dataset": str(args.build / "cases.json")}
        finally:
            provider_observer.reset(token)
            print(f"Build spend: ${recorder.spent:.4f} measured plus up to ${recorder.unreported:.4f} unreported.")


def fetch_batch(urls):
    try:
        return get_live_pages(list(urls), step="page_fetch")
    except ContentsResponseTooLarge:
        if len(urls) == 1:
            return {}
        middle = len(urls) // 2
        return fetch_batch(urls[:middle]) | fetch_batch(urls[middle:])
    except ExaError as exc:
        if exc.stop:
            raise ValueError("The page provider stopped before the dataset could be built.") from exc
        return {}


def classify_lead(row):
    if row["needs_offer_match"]:
        return "offer_match"
    if row["state"] == "not_listed":
        return "closed"
    if (registrable_domain(row["url"]) == "jobgether.com"
            or row["board"] and is_jobgether_repost_board(row["board"]["url"])
            or row["error"] and "repost" in row["error"].casefold()):
        return "repost"
    if row["board"]:
        return "ats"
    if row["index_or_referral"]:
        return "index_or_referral"
    if row["state"] in ("verified", "known"):
        return "employer"
    return "unverified"


def sample_leads(rows):
    buckets = {}
    for row in sorted(rows, key=lambda row: store.digest(row["url"])):
        buckets.setdefault(classify_lead(row), []).append(row)
    offers = buckets.get("offer_match", [])
    if len(offers) < MIN_OFFER_LEADS:
        raise ValueError(f"Only {len(offers)} identifiable Jobgether leads in the restore. Need {MIN_OFFER_LEADS}.")
    chosen = offers[:MIN_OFFER_LEADS]
    buckets["offer_match"] = offers[MIN_OFFER_LEADS:]
    while len(chosen) < PAGE_SAMPLE_SIZE and any(buckets.values()):
        for bucket in buckets.values():
            if bucket:
                chosen.append(bucket.pop(0))
                if len(chosen) == PAGE_SAMPLE_SIZE:
                    break
    return chosen


def saved_reference(row):
    posting = row["posting"]
    if row["state"] in ("verified", "known") and posting:
        if posting.get("raw", {}).get("publisher"):
            return {"opening": opening(posting)}
        if row["board"]:
            return {"opening": {"url": posting["url"], "title": posting["title"],
                                "employer": posting["company"], "publisher": row["board"]["url"]}}
    if row["state"] == "not_listed" and row["error"] != "The posting returned HTTP 404 or 410.":
        return {"closure": row["url"]}
    return {}


def page_reader_dataset(workspace):
    with store.bind_workspace(workspace), store.db(read_snapshot=True) as conn:
        brief = stage_brief(criteria_from(store.profile_data(conn)), "page_reader")
        selected = sample_leads(conn.execute(LEADS).fetchall())
        evidence = {}
        for hit in conn.execute("""SELECT run_id, search FROM run_steps,
                jsonb_array_elements(payload->'searches') AS search
                WHERE run_id=ANY(%s) AND starts_with(step_id,'agent:step:') AND search ? 'source_url'
                ORDER BY position""", (list({row["run_id"] for row in selected}),)):
            search = hit["search"]
            evidence.setdefault((hit["run_id"], search["domains"][0]), []).append(search["source_url"])
    initial = {}
    targets = [row["url"] for row in selected]
    attempted = set()
    for _ in range(web_postings.READER_TURNS):
        if not targets:
            break
        attempted.update(targets)
        for urls in batched(targets, discovery_leads.LEADS_PER_BATCH):
            initial.update(fetch_batch(urls))
        targets = list(dict.fromkeys(
            page.url for url in targets if isinstance(page := initial.get(url), web_postings.PageRedirect)
            and page.url not in attempted
        ))
    redirects = {url: page.url for url, page in initial.items() if isinstance(page, web_postings.PageRedirect)}
    readable = sum(isinstance(initial.get(web_postings._redirect_target(row["url"], redirects)), web_postings.LivePage)
                   for row in selected)
    if readable < MIN_READABLE_LEADS:
        raise ValueError(f"Stop: {readable}/{len(selected)} leads returned a page. Need {MIN_READABLE_LEADS}.")

    rows, review = [], []
    for row in selected:
        url = row["url"]
        first = {url: initial[url]} if url in initial else {}
        pages = first.copy()
        sources = evidence.get((row["run_id"], host_of(url)), [])

        def fetch(urls):
            pages.update({url: initial[url] for url in urls if url in initial})
            missing = [url for url in urls if url not in attempted and url not in pages]
            if missing:
                pages.update(fetch_batch(missing))
            return {url: pages[url] for url in urls if url in pages}

        findings = web_postings.verify_pages(first, fetch=fetch, brief=brief, evidence=sources)
        case_id = store.digest(url)[:20]
        lead = {key: row[key] for key in ("url", "title", "highlight", "needs_offer_match")}
        stratum = classify_lead(row)
        employer = (row["posting"] or {}).get("company")
        group = web_postings.employer_brand(employer) if employer else registrable_domain(url)
        rows.append({"id": case_id, "group": group, "split": "development", "stratum": stratum,
                     "input": {"lead": lead, "brief": brief, "evidence": sources,
                               "pages": {url: asdict(page) if page is not None else None for url, page in pages.items()}}})
        review.append({"id": case_id, "stratum": stratum, "url": url, "title": row["title"],
                       "production_state": row["state"], "production_note": row["error"],
                       "live_pages": [page.url for page in pages.values() if isinstance(page, web_postings.LivePage)],
                       "reader_available_at_capture": findings.reader_error is None and bool(first),
                       "expected": saved_reference(row), "confirmed": False})
    return {"version": "page-reader-v1", "requires_review": True, "cases": rows, "review": review}, {
        "selected_leads": len(rows), "readable_leads": readable, "confirmed": 0, "pending_review": len(rows),
        "offer_match_leads": sum(row["input"]["lead"]["needs_offer_match"] for row in rows),
        "strata": dict(Counter(row["stratum"] for row in rows)),
    }


def capture_preferred_pools(workspace):
    pools, attempted = {}, set()
    observe = provider_observer.get()

    def observe_selection(provider, step, request, maximum, live_call):
        reply = observe(provider, step, request, maximum, live_call)
        if step == "preferred_selection" and not reply["raised"] and reply["parsed"] is not None:
            payload = json.loads(request["payload"])
            pools[payload["company"]] = payload
        return reply

    token = provider_observer.set(observe_selection)
    try:
        with store.bind_workspace(workspace), store.db() as conn, conn.transaction(force_rollback=True):
            # The normal search bookkeeping stays inside this rollback.
            with store.bind_connection_pool(SimpleNamespace(connection=lambda: nullcontext(conn))):
                criteria = criteria_from(store.profile_data(conn))
                companies = {name for name in criteria["preferred_employers"] if not store.lead_suppression(conn, "", name)}
                if not companies:
                    raise ValueError("The restored workspace has no preferred employers eligible for search.")
                while attempted != companies:
                    conn.execute("UPDATE screening_usage SET preferred_attempts=0")
                    run_id = store.enqueue_run(conn, "search")
                    preferred.search_companies({"id": run_id}, verify_shortlist=False)
                    steps = conn.execute("SELECT payload,state,stop,error FROM run_steps WHERE run_id=%s AND starts_with(step_id,'preferred:')",
                                         (run_id,)).fetchall()
                    new = {step["payload"]["company"] for step in steps} - attempted
                    if stopped := next((step for step in steps if step["stop"]), None):
                        raise ValueError(f"Preferred-employer search stopped: {stopped['error']}")
                    if not new:
                        raise ValueError("Preferred-employer search stopped before visiting every due employer.")
                    if any(step["state"] in ("error", "partial") and step["payload"]["company"] not in pools
                           for step in steps):
                        raise ValueError("A preferred-employer search failed before saving its selection pool.")
                    attempted.update(new)
    finally:
        provider_observer.reset(token)
    if not pools:
        raise ValueError("No preferred employer produced a selection pool.")
    return pools, attempted


def preferred_reference(url, company, pages, findings):
    destination = web_postings._redirect_target(url, findings.redirects)
    if url in findings.closures or destination in findings.closures or any(
        candidate in pages and pages[candidate] is None for candidate in (url, destination)
    ):
        return "not an opening"
    if posting := findings.postings.get(destination):
        return ("verified" if web_postings.employer_brand(posting["company"]) == web_postings.employer_brand(company)
                else "not an opening")
    if isinstance(pages.get(destination), web_postings.LivePage) and not ats_lead(destination):
        try:
            watchable_board(destination)
        except ValueError:
            pass
        else:
            return "not an opening"
    return "unknown"


def preferred_ats_references(urls, company):
    boards, requisitions, references = {}, defaultdict(dict), {}
    for url in dict.fromkeys(urls):
        if native := ats_lead(url):
            board, requisition = native
            if is_jobgether_repost_board(board["url"]):
                references[url] = "not an opening"
                continue
            boards[board["url"]] = board
            requisitions[board["url"]][url] = requisition

    checks = [(board, {"exact_urls": list(requisitions[endpoint])} if board["kind"] in DETAIL_BOARDS else {})
              for endpoint, board in boards.items()]
    employer = web_postings.employer_brand(company)
    for board, _, postings, failure in collect_boards(checks, collect):
        targets = requisitions[board["url"]]
        posted, closed = match_board_requisitions(board, set(targets.values()), postings, failure)
        for url, requisition in targets.items():
            if posting := posted.get(requisition):
                actual_company = posting["company"]
                if web_postings.employer_brand(actual_company) == employer:
                    references[url] = "verified"
                elif actual_company == board["name"]:
                    # The normalizer can fall back to the URL slug when the board omits the employer.
                    references[url] = "unknown"
                else:
                    references[url] = "not an opening"
            else:
                references[url] = "not an opening" if requisition in closed else "unknown"
    return references


def preferred_selection_dataset(workspace):
    pools, attempted = capture_preferred_pools(workspace)
    with store.bind_workspace(workspace), store.db(read_snapshot=True) as conn:
        brief = stage_brief(criteria_from(store.profile_data(conn)), "page_reader")
    rows = []
    for company, payload in pools.items():
        expected, destinations = {}, {}
        for batch in batched(payload["results"], discovery_leads.LEADS_PER_BATCH):
            pages = fetch_batch([result["url"] for result in batch])

            def fetch(urls):
                read = fetch_batch(urls)
                pages.update(read)
                return read

            findings = web_postings.verify_pages(pages.copy(), fetch=fetch, brief=brief | {"preferred_employer": company})
            for result in batch:
                url, item_id = result["url"], str(result["id"])
                destinations[item_id] = web_postings._redirect_target(url, findings.redirects)
                expected[item_id] = preferred_reference(url, company, pages, findings)
        native = preferred_ats_references(filter(None, destinations.values()), company)
        expected = {item_id: native.get(url, expected[item_id]) for item_id, url in destinations.items()}
        company_id = store.digest(company.casefold())[:20]
        rows.append({"id": company_id, "group": company_id, "split": "development",
                     "input": payload, "expected": expected})
    return {"version": "preferred-selection-v1", "cases": rows}, {
        "employers_searched": len(attempted), "pools": len(rows),
        "results_labeled": sum(len(row["expected"]) for row in rows),
    }
