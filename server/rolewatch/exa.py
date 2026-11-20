"""Bounded web discovery. Only exact public ATS matches enter screening."""
import json
import os
import re
from collections import defaultdict
from subprocess import TimeoutExpired
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from psycopg.types.json import Jsonb

from .collector import collect, validate_source
from .criteria import configured_queries
from .store import (assessment_mode, db, digest, employer_suppression,
                    lead_suppression, record_presence, version_posting)

QUERIES = (
    ("Production agents", "Senior staff principal engineer building production LLM agent runtimes, tool orchestration or applied agentic AI"),
    ("Context and retrieval", "Senior staff engineer building production context systems, knowledge graphs, retrieval, RAG or MCP infrastructure"),
    ("AI evaluation", "Senior staff engineer building LLM or agent evaluation platforms, evaluation harnesses or production observability"),
    ("Applied AI delivery", "Senior forward deployed AI engineer or hands-on AI architect implementing production LLM and agent systems"),
    ("Data platform", "Staff principal lead data engineer or technical Head of Data owning data platform architecture and implementation"),
    ("Startup careers", "International AI startup careers openings for senior hands-on applied AI, agent infrastructure, or staff data engineering"),
)
SCOPE = ". Active employer job postings for remote work from Brazil, Latin America or worldwide."
RESULTS_PER_QUERY = 20


class SearchError(RuntimeError):
    def __init__(self, message: str, *, stop=False):
        super().__init__(message)
        self.stop = stop


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirect())


def _parts(url):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"\s|[\\\x00-\x1f]", url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password and not parts.port:
            if parts.netloc.lower() == parts.hostname and "." in parts.hostname:
                return parts
    except ValueError:
        pass
    return None


def ats_lead(url: str):
    """Derive a board and exact requisition from a supported public job URL."""
    parts = _parts(url)
    if not parts:
        return None
    host = parts.hostname
    path = re.sub(r"/(?:apply|application)$", "", parts.path.rstrip("/"))
    if host == "jobs.ashbyhq.com":
        kind, endpoint, pattern = "ashby", "https://api.ashbyhq.com/posting-api/job-board/{}", r"/([^/]+)/([a-zA-Z0-9_-]+)"
    elif host in ("jobs.lever.co", "jobs.eu.lever.co"):
        api = "api.eu.lever.co" if host == "jobs.eu.lever.co" else "api.lever.co"
        kind, endpoint, pattern = "lever", f"https://{api}/v0/postings/{{}}", r"/([^/]+)/([a-zA-Z0-9_-]+)"
    elif host in ("job-boards.greenhouse.io", "boards.greenhouse.io"):
        kind, endpoint, pattern = "greenhouse", "https://boards-api.greenhouse.io/v1/boards/{}/jobs", r"/([^/]+)/jobs/(\d+)"
    else:
        return None
    match = re.fullmatch(pattern, path)
    if match:
        slug, requisition = match.groups()
        try:
            board_url = validate_source(kind, endpoint.format(slug))
        except ValueError:
            return None
        return {"name": slug, "kind": kind, "url": board_url}, requisition.lower()
    return None


def _lead_url(raw: str) -> str | None:
    parts = _parts(raw)
    if not parts:
        return None
    if ats_lead(raw):
        path = re.sub(r"/(?:apply|application)$", "", parts.path.rstrip("/"))
        host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else parts.hostname
        return urlunsplit(("https", host, path, "", ""))
    query = [(key, value) for key, value in parse_qsl(parts.query)
             if not key.lower().startswith("utm_") and key.lower() not in ("ref", "gh_src", "lever-source")]
    return urlunsplit(("https", parts.hostname, parts.path, urlencode(sorted(query)), ""))


def search(query: str, *, include_domains: list[str] | None = None) -> tuple[list[dict], float | None]:
    key = os.getenv("EXA_API_KEY", "").strip()
    if not key:
        raise SearchError("Set EXA_API_KEY in .env and recreate the worker.", stop=True)
    payload = {"query": query, "type": "auto", "numResults": RESULTS_PER_QUERY, "userLocation": "BR",
               "contents": {"highlights": True, "extras": {"links": 20}}}
    if include_domains:
        payload["includeDomains"] = include_domains
    request = Request(
        "https://api.exa.ai/search",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "x-api-key": key},
        method="POST",
    )
    try:
        with OPENER.open(request, timeout=25) as response:
            body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise SearchError("Exa response exceeded the size limit.")
        result = json.loads(body)
    except HTTPError as error:
        raise SearchError(f"Exa returned HTTP {error.code}. Check the key, credits, or rate limit.",
                          stop=error.code in (401, 402, 403, 429)) from None
    except (URLError, OSError, ValueError):
        raise SearchError("Exa did not return a readable search response.") from None
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise SearchError("Exa did not return a result list.")
    leads = {}
    for item in result["results"][:RESULTS_PER_QUERY]:
        if not isinstance(item, dict) or not (url := _lead_url(item.get("url"))):
            continue
        extras = item.get("extras")
        links = extras.get("links") if isinstance(extras, dict) else None
        if not ats_lead(url) and isinstance(links, list):
            employer_links = {_lead_url(link) for link in links if ats_lead(link)}
            if len(employer_links) == 1:
                url = employer_links.pop()
        highlights = item.get("highlights")
        excerpt = next((value for value in highlights if isinstance(value, str) and value.strip()), "") if isinstance(highlights, list) else ""
        leads.setdefault(url, {"url": url, "title": str(item.get("title") or url)[:300],
                               "highlight": excerpt[:650]})
    cost = result.get("costDollars")
    total = cost.get("total") if isinstance(cost, dict) else None
    return list(leads.values()), total if isinstance(total, (float, int)) else None


def discovery_run(run, *, finalize=True):
    if run["kind"] == "search" and not os.getenv("EXA_API_KEY", "").strip():
        return
    receipts = list(run["sources"])
    finished = {receipt["id"] for receipt in receipts}
    plan = run.get("search_plan")
    if plan is None:
        with db() as conn:
            profile = conn.execute("SELECT data FROM profile").fetchone()["data"]
            plan = configured_queries(profile) if profile.get("criteria") else list(QUERIES)
            sites = [site.strip() for site in os.getenv("ROLEWATCH_EXA_JOB_SITES", "").split(",") if site.strip()]
            if sites:
                plan.extend([
                    ("Job sites – applied AI", "Senior hands-on LLM agents, retrieval, evaluation, or AI architecture job listings", sites),
                    ("Job sites – data platforms", "Staff, Principal, Lead, and technical Head of Data platform engineering job listings", sites),
                ])
            conn.execute("UPDATE runs SET search_plan=%s WHERE id=%s", (Jsonb(plan), run["id"]))
    if not any(receipt.get("stop") for receipt in receipts):
        for label, query, *domains in plan:
            query_id = "exa:" + label
            if query_id in finished:
                continue
            receipt = {"id": query_id, "name": label, "state": "ok", "seen": 0, "error": None}
            try:
                leads, cost = search(query + SCOPE, include_domains=domains[0]) if domains else search(query + SCOPE)
                receipt.update(seen=len(leads), cost_usd=cost)
            except SearchError as exc:
                receipt.update(state="error", error=str(exc), stop=exc.stop)
                leads = []
            receipts.append(receipt)
            with db() as conn:
                for lead in leads:
                    matched = ats_lead(lead["url"])
                    suppressed = lead_suppression(conn, lead["url"], matched[0]["name"] if matched else "")
                    conn.execute(
                        """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                        (run["id"], lead["url"], lead["title"], lead["highlight"], label,
                         Jsonb(matched[0]) if matched else None, matched[1] if matched else None,
                         "excluded" if suppressed else ("pending" if matched else "manual")),
                    )
                conn.execute(
                    """UPDATE runs SET sources=%s,
                       seen=(SELECT COALESCE(sum((x->>'seen')::int),0) FROM jsonb_array_elements(%s::jsonb) x
                             WHERE x->>'id' NOT LIKE 'exa:%%')+
                            (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
                       WHERE id=%s""",
                    (Jsonb(receipts), Jsonb(receipts), run["id"], run["id"]),
                )
            if receipt.get("stop"):
                break

    with db() as conn:
        profile = conn.execute("SELECT data FROM profile").fetchone()["data"]
        pending = conn.execute(
            "SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending'", (run["id"],),
        ).fetchall()
        sources = {row["url"].split("?")[0]: row for row in conn.execute("SELECT * FROM sources")}
    by_board = defaultdict(list)
    for lead in pending:
        by_board[lead["board"]["url"]].append(lead)
    for board_url, leads in by_board.items():
        board = sources.get(board_url) or {**leads[0]["board"], "id": digest(board_url)[:20]}
        try:
            postings = collect(board)
        except (RuntimeError, ValueError, OSError, TimeoutExpired) as exc:
            with db() as conn:
                conn.execute(
                    """UPDATE discovery_leads SET state='board_unavailable',error=%s
                       WHERE run_id=%s AND board->>'url'=%s AND state='pending'""",
                    (str(exc)[:200], run["id"], board_url),
                )
            continue
        posted = {}
        for posting in postings:
            # Use both the documented raw requisition ID and its public ATS URL.
            raw_id = posting["raw"].get("id")
            if raw_id is not None:
                posted[str(raw_id).lower()] = posting
            public = ats_lead(posting["url"])
            if public and public[0]["url"] == board_url:
                posted[public[1]] = posting
        with db() as conn:
            count = 0
            for lead in leads:
                posting = posted.get(lead["requisition"])
                job_id = None
                if posting:
                    suppression = employer_suppression(conn, posting)
                    if suppression in ("known", "excluded"):
                        state = suppression
                    else:
                        job_id = digest(posting["key"])[:24]
                        count += version_posting(conn, posting, profile, assessment_mode("live"), run["id"])
                        record_presence(conn, board["id"], [job_id])
                        state = "known" if suppression == "tracked" else "verified"
                else:
                    state = "not_listed"
                conn.execute(
                    """UPDATE discovery_leads SET state=%s,job_id=%s WHERE run_id=%s AND url=%s""",
                    (state, job_id, run["id"], lead["url"]),
                )
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (count, run["id"]))
    if finalize:
        with db() as conn:
            failures = next((item["error"] for item in receipts if item["state"] == "error"), None)
            board_errors = conn.execute(
                "SELECT 1 FROM discovery_leads WHERE run_id=%s AND state='board_unavailable' LIMIT 1",
                (run["id"],),
            ).fetchone()
            if failures and not any(item["state"] == "ok" for item in receipts):
                state = "error"
            else:
                state = "partial" if failures or board_errors else "complete"
            conn.execute(
                "UPDATE runs SET state=%s,error=%s,finished_at=now(),lease_until=NULL WHERE id=%s",
                (state, failures or ("Some employer boards could not be verified." if board_errors else None), run["id"]),
            )
