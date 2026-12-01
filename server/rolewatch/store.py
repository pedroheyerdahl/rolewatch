"""Postgres persistence for sources, posting versions, and user actions."""
import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4
from urllib.parse import parse_qsl, urlsplit

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .collector import (_location, _salary, ats_lead, employer_headquarters, location_for,
                        posting_key, posting_location, validate_source)
from .criteria import criteria_from, migrate_work_criteria
from .employer import employer_binding
from .retrieval import embedding_mode

DEFAULT_DB_URL = "postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch"
# Bump when the screening rules change so every open posting is assessed again.
POLICY = "2026-12-v2"
IDENTITY_VERSION = 2
STATUSES = (
    "Not applied yet", "Decided not to apply", "Submitted", "Interviewing",
    "Offer", "Rejected", "Incomplete", "Unknown",
)
APPLIED_STATUSES = ("Submitted", "Interviewing", "Offer", "Rejected")
STARTER_SOURCES = (
    ("CaptivateIQ", "lever", "https://api.lever.co/v0/postings/captivateiq"),
    ("Sourcegraph", "greenhouse", "https://boards-api.greenhouse.io/v1/boards/sourcegraph91/jobs"),
    ("Fireworks AI", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fireworks"),
    ("TuxCare", "workable", "https://apply.workable.com/api/v1/widget/accounts/tuxcare"),
    ("Genesys", "workday", "https://genesys.wd1.myworkdayjobs.com/wday/cxs/genesys/Genesys/jobs"),
)


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DB_URL)


def db():
    return psycopg.connect(database_url(), row_factory=dict_row)


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def posting_id(posting: dict) -> str:
    return digest(posting["key"])[:24]


def copy_identity(posting):
    """Fingerprint advertised terms independently of a candidate's screening result."""
    raw = posting.get("raw") or {}
    if raw.get("demo"):
        return None
    lead = ats_lead(posting.get("url") or "")
    normalize = lambda value: " ".join(str(value or "").casefold().split())
    description = normalize(posting.get("description"))
    location = normalize(posting.get("location"))
    title = normalize(posting.get("title"))
    company = normalize(posting.get("company"))
    if not (lead and lead[1] and company and title and location and len(description) >= 250):
        return None
    kind = lead[0]["kind"]
    _, scope, evidence = _location(kind, raw)
    if evidence == "Not disclosed":
        evidence = posting.get("location_evidence") or posting["location"]
        scope = ("excluded" if posting.get("location_scope") == "excluded"
                 else location_for(evidence, "BR"))
    salary, maximum = _salary(kind, raw) if raw and kind == "ashby" else (posting.get("salary"), posting.get("salary_usd_max"))
    evidence = normalize(evidence or location)
    # Some global remote ads use an office city as the board label, not the work location.
    if ("remote" in description and "global offices" in description and "local equivalent" in description
            and not re.search(r"\b(?:remote|hybrid|on[ -]?site|only|must)\b", location)):
        office_labels = set(location.split(" | "))
        evidence = " | ".join(part for part in evidence.split(" | ") if part not in office_labels)
        location = ""
    terms = [lead[0]["url"], company, title, description, location, evidence, salary, maximum, scope]
    return "copy:" + digest([normalize(term) for term in terms])


def identity_keys(posting):
    """Strong opening aliases: the exact requisition and the normalized application link."""
    if (posting.get("raw") or {}).get("demo"):
        return []
    company = " ".join(posting.get("company", "").casefold().split())
    title = " ".join(posting.get("title", "").casefold().split())
    keys = set()
    for url in (posting.get("url"), posting.get("application_url")):
        if not url:
            continue
        lead = ats_lead(url)
        # Employer pages may link every opening to the same application form.
        if posting.get("key", "").startswith("web:") and url != posting.get("url") and not lead:
            continue
        try:
            parts = urlsplit(url)
            path = parts.path.rstrip("/")
            if path.endswith("/application"):
                path = path[:-len("/application")].rstrip("/")
            uuid = re.search(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", path, re.I)
            if uuid and company and title:
                keys.add("uuid:" + digest([uuid.group(1).lower(), company, title]))
        except ValueError:
            continue
        if lead:
            board, req = lead
            keys.add("ats:" + posting_key(board["kind"], board["url"], req).casefold())
            continue
        try:
            host = parts.hostname or ""
            query = sorted((name, value) for name, value in parse_qsl(parts.query)
                           if not name.lower().startswith("utm_") and name.lower() not in ("ref", "source", "trk"))
        except ValueError:
            continue
        if parts.scheme == "https" and host and parts.path not in ("", "/"):
            keys.add("url:" + digest([host, parts.path.rstrip("/"), query, company, title]))
    if copy := copy_identity(posting):
        keys.add(copy)
    return sorted(keys)


def find_job_identity(conn, keys):
    if not keys:
        return None
    rows = conn.execute(
        """SELECT id, status, next_action, posting->>'key' AS key, identity_keys, posting, url FROM jobs
           WHERE duplicate_of IS NULL AND identity_keys && %s""", (keys,),
    ).fetchall()
    if not rows:
        return None
    return min(rows, key=lambda row: (row["status"] not in APPLIED_STATUSES,
                                      row["status"] == "Not applied yet" and not row["next_action"], row["id"]))


def remember_identities(conn, job_id, keys):
    conn.execute("""UPDATE jobs SET identity_keys=ARRAY(
        SELECT DISTINCT unnest(COALESCE(identity_keys,'{}') || %s::text[]))
        WHERE id=%s AND (identity_keys IS NULL OR NOT identity_keys @> %s::text[])""", (keys, job_id, keys))


def index_posting(conn, job_id, keys):
    conn.execute("""UPDATE jobs SET identity_keys=ARRAY(
        SELECT DISTINCT unnest(ARRAY(
            SELECT key FROM unnest(COALESCE(identity_keys,'{}')) key WHERE key NOT LIKE 'copy:%%'
        ) || %s::text[])), identity_version=%s
        WHERE id=%s""", (keys, IDENTITY_VERSION, job_id))


def merge_job_identity(conn, duplicate, canonical, keys):
    conn.execute("UPDATE jobs SET duplicate_of=%s WHERE id=%s", (canonical, duplicate))
    conn.execute("UPDATE application_events SET job_id=%s WHERE job_id=%s", (canonical, duplicate))
    conn.execute("""INSERT INTO job_sources(job_id,source_id,last_seen_at,on_board)
        SELECT %s,source_id,last_seen_at,on_board FROM job_sources WHERE job_id=%s
        ON CONFLICT (job_id,source_id) DO UPDATE SET
        last_seen_at=GREATEST(job_sources.last_seen_at,excluded.last_seen_at),
        on_board=job_sources.on_board OR excluded.on_board""", (canonical, duplicate))
    remember_identities(conn, canonical, keys)


def backfill_job_identities(conn):
    """Index existing rows in application-first order and retain duplicate rows for history."""
    conn.execute("SELECT pg_advisory_xact_lock(111919)")
    rows = conn.execute("""SELECT j.id,j.company,j.title,j.posting FROM jobs j
        LEFT JOIN assessments a ON a.version=j.current_version
        WHERE j.identity_keys IS NULL ORDER BY (j.status<>ALL(%s)), (j.status='Not applied yet'),
        (SELECT max(e.recorded_at) FROM application_events e WHERE e.job_id=j.id) DESC NULLS LAST,
        COALESCE(a.state IN ('complete','review'),false) DESC,j.id""", (list(APPLIED_STATUSES),)).fetchall()
    for row in rows:
        posting = {**row["posting"], **{key: row[key] for key in ("company", "title")}}
        keys = [key for key in identity_keys(posting) if not key.startswith("copy:")]
        match = find_job_identity(conn, keys)
        if match:
            merge_job_identity(conn, row["id"], match["id"], keys)
        remember_identities(conn, row["id"], keys)

    # Preserve separately tracked records rather than discarding either action.
    rows = conn.execute("""SELECT j.id,j.company,j.title,j.posting,j.status,j.next_action
        FROM jobs j WHERE j.duplicate_of IS NULL AND j.identity_version<>%s
        ORDER BY (j.status<>ALL(%s)), (j.status='Not applied yet' AND j.next_action IS NULL), j.id""",
        (IDENTITY_VERSION, list(APPLIED_STATUSES))).fetchall()
    for row in rows:
        posting = {**row["posting"], **{key: row[key] for key in ("company", "title")}}
        copies = [copy] if (copy := copy_identity(posting)) else []
        index_posting(conn, row["id"], copies)
        match = find_job_identity(conn, copies)
        if match and match["id"] != row["id"] and row["status"] == "Not applied yet" and not row["next_action"]:
            merge_job_identity(conn, row["id"], match["id"], copies)


def search_times(conn):
    times = conn.execute("SELECT search_times FROM profile").fetchone()["search_times"]
    if times is not None:
        return times
    return [value.strip() for value in os.getenv("ROLEWATCH_SEARCH_TIMES", "").split(",") if value.strip()]


def profile_data(conn, *, lock=False) -> dict:
    return conn.execute("SELECT data FROM profile" + (" FOR UPDATE" if lock else "")).fetchone()["data"]


def save_profile(conn, data: dict):
    conn.execute("UPDATE profile SET data=%s", (Jsonb(data),))


def add_source(conn, name: str, kind: str, url: str) -> dict:
    """Watch a board. The canonical URL is its identity; adding it again renames it."""
    url = validate_source(kind, url)
    return conn.execute(
        """INSERT INTO sources(id,name,kind,url) VALUES (%s,%s,%s,%s)
           ON CONFLICT (url) DO UPDATE SET name=excluded.name RETURNING id,name,kind,url""",
        (digest(url)[:20], name, kind, url),
    ).fetchone()


def watch_board(conn, name: str, kind: str, url: str):
    """Start watching a board the candidate applies to or that produced a match. Keeps an existing name."""
    conn.execute("INSERT INTO sources(id,name,kind,url) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                 (digest(url)[:20], name, kind, validate_source(kind, url)))


def employer_suppression(conn, posting: dict) -> str | None:
    job_id = posting_id(posting)
    if conn.execute("SELECT 1 FROM known_jobs WHERE id=%s", (job_id,)).fetchone():
        return "known"
    existing = conn.execute("SELECT status FROM jobs WHERE id=%s", (job_id,)).fetchone()
    # Refresh native applications without rescreening. History imports keep their original data.
    if existing and existing["status"] != "Not applied yet":
        return "tracked"
    return lead_suppression(conn, posting.get("url", ""), posting.get("company", ""))


def lead_suppression(conn, url: str, employer: str = "") -> str | None:
    alias = " ".join(employer.split()).casefold()
    if alias and conn.execute("SELECT 1 FROM employer_exclusions WHERE name=%s", (alias,)).fetchone():
        return "excluded"
    host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    domains = conn.execute("SELECT name FROM employer_exclusions WHERE name LIKE 'domain:%'").fetchall()
    if any(host == (domain["name"][7:]) or host.endswith("." + domain["name"][7:]) for domain in domains):
        return "excluded"
    return None


def initialize():
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111916)")
        conn.execute(Path(__file__).with_name("schema.sql").read_text())
        conn.execute("INSERT INTO profile(data) VALUES (%s) ON CONFLICT DO NOTHING",
                     (Jsonb({"facts": [], "languages": []}),))
        backfill_job_identities(conn)
        profile = conn.execute("SELECT data,screening_policy FROM profile FOR UPDATE").fetchone()
        if profile["screening_policy"] != POLICY:
            data = profile["data"]
            if "criteria" in data and profile["screening_policy"] is None:
                data = {**data, "criteria": migrate_work_criteria(data["criteria"])}
            conn.execute("UPDATE profile SET data=%s,screening_policy=%s", (Jsonb(data), POLICY))
            recheck_open_jobs(conn, data)
        if not conn.execute("SELECT 1 FROM sources LIMIT 1").fetchone():
            for source in STARTER_SOURCES:
                add_source(conn, *source)


def assessment_mode(kind: str) -> str:
    if kind == "demo":
        return "fixture"
    return "model" if os.getenv("ROLEWATCH_MODEL") else "manual"


def enqueue_run(conn, kind: str):
    run_id = uuid4()
    conn.execute("INSERT INTO runs(id,kind) VALUES (%s,%s)", (run_id, kind))
    return run_id


def screening_content(posting: dict) -> dict:
    content = {key: value for key, value in posting.items() if key not in ("countries", "url", "application_url")}
    if "company" in content:
        content["company"] = " ".join(content["company"].casefold().split())
    for key in ("location", "location_evidence"):
        if key in content:
            content[key] = sorted({text.strip() for text in content[key].split("|") if text.strip()})
    return content


def screening_profile(profile: dict) -> dict:
    criteria = criteria_from(profile)
    for field in ("titles", "skills", "avoid"):
        criteria[field] = sorted(criteria[field], key=str.casefold)
    return {**profile, "criteria": criteria}


def record_run_posting(conn, run_id, job_id: str, disposition: str):
    # A second sighting on another source must not overwrite an assessment queued by this run.
    conn.execute(
        """INSERT INTO run_postings(run_id,job_id,disposition) VALUES (%s,%s,%s)
           ON CONFLICT (run_id,job_id) DO UPDATE SET disposition=excluded.disposition
           WHERE run_postings.disposition='reused' AND excluded.disposition<>'reused'""",
        (run_id, job_id, disposition),
    )


def screening_posting(posting: dict, residence: str) -> dict:
    """Prepare the same screening facts for new assessments and historical replay."""
    raw = posting.get("raw")
    name = raw.get("company_name") if isinstance(raw, dict) else None
    if isinstance(name, str) and name.strip():
        posting = {**posting, "employer_name": name.strip()}
    name = posting.get("employer_name", posting.get("company", ""))
    country, hq_evidence = employer_headquarters(posting.get("description", ""), name)
    posting = {key: value for key, value in posting.items() if key not in ("employer_hq_country", "employer_hq_evidence")}
    if country:
        posting.update(employer_hq_country=country, employer_hq_evidence=hq_evidence)
    if posting.get("key", "").startswith("ashby:") and isinstance(posting.get("raw"), dict):
        salary, maximum = _salary("ashby", posting["raw"], residence)
        posting = {**posting, "salary": salary, "salary_usd_max": maximum}
    scope_hint = posting.get("location_scope")
    structured_exclusion = False
    if isinstance(raw, dict) and (raw.get("screening_locations") or (residence == "BR" and raw.get("workplaceType"))):
        # Older postings combined remote options and other office locations in the saved evidence.
        _, scope_hint, evidence = _location(posting["key"].split(":", 1)[0], raw)
        structured_exclusion = scope_hint == "excluded"
        if raw.get("screening_locations") or structured_exclusion:
            posting = {**posting, "location_evidence": evidence}
    scope = location_for(posting.get("location_evidence") or posting.get("location", ""), residence)
    if residence == "BR" and (structured_exclusion or (scope == "unknown" and scope_hint == "excluded")):
        scope = "excluded"
    quote, scope = posting_location(posting.get("description", ""), residence, scope)
    if quote:
        posting = {**posting, "location_evidence": quote}
    return {**posting, "location_scope": "brazil" if scope == "eligible" else scope}


def recheck_open_jobs(conn, profile):
    jobs = conn.execute("""SELECT posting,url FROM jobs j WHERE status='Not applied yet'
        AND duplicate_of IS NULL AND NOT COALESCE((posting->'raw'->>'demo')::boolean,false)
        AND EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)""").fetchall()
    if not jobs:
        return
    run_id = enqueue_run(conn, "live")
    mode = assessment_mode("live")
    count = sum(version_posting(conn, row["posting"], profile, mode, run_id, display_url=row["url"]) for row in jobs)
    conn.execute("""UPDATE runs SET state='screening',collection_started_at=now(),sources=%s,
                    seen=%s,new_versions=%s WHERE id=%s""",
                 (Jsonb([{"id": "criteria", "state": "ok"}]), len(jobs), count, run_id))
    settle_run(conn, run_id, collected=True)


def reuse_assessment(conn, version, job_id, run_id):
    retry = conn.execute("""UPDATE assessments SET state='queued',attempts=0,error=NULL,run_id=%s,
            retry_generation=retry_generation+(state='complete')::integer,retry_after=NULL
        WHERE version=%s AND (state IN ('error','superseded') OR (state='complete' AND retry_after<=now()))
        RETURNING version""", (run_id, version)).fetchone()
    record_run_posting(conn, run_id, job_id, "updated" if retry else "reused")
    return bool(retry)


def version_posting(conn, posting: dict, profile: dict, mode: str, run_id, *, display_url=None) -> bool:
    """Insert one assessment per material version and profile/policy context."""
    profile = {key: value for key, value in profile.items() if key not in ("resume", "resume_evidence")}
    criteria = criteria_from(profile)
    posting = screening_posting(posting, criteria["residence"])
    display_url = display_url or posting["url"]
    job_id = posting_id(posting)
    # Raw ATS representations include display markup and volatile fetch metadata.
    material = {key: value for key, value in posting.items() if key != "raw"}
    model = os.getenv("ROLEWATCH_MODEL", "") if mode == "model" else ""
    verifier = os.getenv("ROLEWATCH_VERIFY_MODEL", "") if mode == "model" else ""
    context = [profile, POLICY, mode, model, verifier, embedding_mode(mode)]
    version = digest([material, *context])
    current = conn.execute("""SELECT current_version,status,url,posting->>'application_url' AS application_url
                              FROM jobs WHERE id=%s FOR UPDATE""", (job_id,)).fetchone()
    if current and current["current_version"] == version:
        links = {"url": posting["url"], "application_url": posting.get("application_url")}
        if current["url"] != display_url or current["application_url"] != links["application_url"]:
            conn.execute("UPDATE jobs SET url=%s,posting=posting || %s WHERE id=%s",
                         (display_url, Jsonb(links), job_id))
        if current["status"] != "Not applied yet":
            return False
        existing = conn.execute("SELECT 1 FROM assessments WHERE version=%s", (version,)).fetchone()
        if existing:
            return reuse_assessment(conn, version, job_id, run_id)
    if current and current["status"] == "Not applied yet":
        previous = conn.execute("""SELECT input FROM assessments WHERE version=%s
            AND (state IN ('complete','review') OR retry_generation > 0)""",
                                (current["current_version"],)).fetchone()
        if previous:
            old_posting, old_profile = previous["input"]["posting"], previous["input"]["profile"]
            if (screening_content(old_posting) == screening_content(material)
                    and (criteria["employer_preference"] != "exclude-local"
                         or employer_binding(old_posting) == employer_binding(material))
                    and screening_profile(old_profile) == screening_profile(profile)
                    and digest([old_posting, old_profile, *context[1:]]) == current["current_version"]):
                conn.execute("""UPDATE jobs SET url=%s,posting=%s WHERE id=%s
                    AND (url IS DISTINCT FROM %s OR posting IS DISTINCT FROM %s)""",
                             (display_url, Jsonb(posting), job_id, display_url, Jsonb(posting)))
                return reuse_assessment(conn, current["current_version"], job_id, run_id)
    conn.execute(
        """INSERT INTO jobs(id,title,company,url,current_version,posting)
           VALUES (%s,%s,%s,%s,%s,%s)
           ON CONFLICT (id) DO UPDATE SET title=excluded.title,company=excluded.company,
           url=excluded.url,current_version=excluded.current_version,posting=excluded.posting""",
        (job_id, posting["title"], posting["company"], display_url, version, Jsonb(posting)),
    )
    if current and current["status"] != "Not applied yet":
        return False
    inserted = conn.execute(
        """INSERT INTO assessments(version,job_id,run_id,input) VALUES (%s,%s,%s,%s)
           ON CONFLICT (version) DO UPDATE SET state='queued',attempts=0,error=NULL,run_id=excluded.run_id
           WHERE assessments.state IN ('error','superseded') RETURNING version""",
        (version, job_id, run_id, Jsonb({"posting": material, "profile": profile, "mode": mode})),
    ).fetchone()
    disposition = ("updated" if current else "new") if inserted else "reused"
    record_run_posting(conn, run_id, job_id, disposition)
    return bool(inserted)


def ingest_posting(conn, posting, profile, mode, run_id, *, board_urls=None):
    """Resolve a job once for both discovery and watched boards before queuing screening."""
    native = posting_id(posting)
    suppression = None if mode == "fixture" else employer_suppression(conn, posting)
    if suppression == "excluded":
        return None, False, suppression
    keys = identity_keys(posting)
    if keys:
        conn.execute("SELECT pg_advisory_xact_lock(111919)")
    incoming_lead = ats_lead(posting.get("url") or "")
    match = find_job_identity(conn, [key for key in keys if not key.startswith("copy:")])
    # Earlier copy merges could store a different same-board requisition as an alias.
    matched_lead = match and ats_lead(match["posting"].get("url") or "")
    if (incoming_lead and matched_lead and incoming_lead[0]["url"] == matched_lead[0]["url"]
            and incoming_lead[1] != matched_lead[1]
            and not (set(keys) & {key for key in identity_keys(match["posting"]) if not key.startswith("copy:")})):
        match = None
    fallbacks = []
    if incoming_lead:
        fallbacks = conn.execute("""SELECT id,posting,identity_keys FROM jobs WHERE url=%s
            AND posting->>'url' IS DISTINCT FROM url AND duplicate_of IS NULL""", (posting["url"],)).fetchall()
    copies = [key for key in keys if key.startswith("copy:")]
    for row in fallbacks:
        original = ats_lead(row["posting"].get("url") or "")
        if (original and original[0]["url"] == incoming_lead[0]["url"]
                and original[1] != incoming_lead[1] and set(copies).isdisjoint(row["identity_keys"] or [])):
            conn.execute("UPDATE jobs SET url=posting->>'url' WHERE id=%s", (row["id"],))
    # Older indexed records predate UUID aliases. Search only matching employer/title rows.
    uuid_keys = [key for key in keys if key.startswith("uuid:")]
    if uuid_keys and posting["key"].startswith("web:") and (not match or match["id"] == native):
        candidates = conn.execute("""SELECT id,status,posting->>'key' AS key,identity_keys,posting,url,company,title
            FROM jobs WHERE duplicate_of IS NULL AND lower(regexp_replace(trim(company),'\\s+',' ','g'))=%s
            AND lower(regexp_replace(trim(title),'\\s+',' ','g'))=%s""",
            (" ".join(posting.get("company", "").casefold().split()),
             " ".join(posting.get("title", "").casefold().split()))).fetchall()
        candidates = [row for row in candidates if set(uuid_keys) & set(identity_keys(
            {**row["posting"], **{name: row[name] for name in ("company", "title")}}))]
        if match and all(row["id"] != match["id"] for row in candidates):
            candidates.append(match)
        if candidates:
            match = min(candidates, key=lambda row: (row["status"] not in APPLIED_STATUSES,
                        row["status"] == "Not applied yet", row["key"].startswith("web:"), row["id"]))
    if not match and (copy := find_job_identity(conn, copies)) and copy["id"] != native:
        job_id = copy["id"]
        if copy["status"] != "Not applied yet":
            return job_id, False, "tracked"
        display_url = copy["url"]
        if board_urls is not None and display_url not in board_urls and copy["posting"]["url"] not in board_urls:
            display_url = posting["url"]
        queued = version_posting(conn, copy["posting"], profile, mode, run_id, display_url=display_url)
        return job_id, queued, "verified"
    # A web sighting must not replace a still-active native board representation,
    # including when the canonical ID was originally created from the web page.
    active_board = match and posting["key"].startswith("web:") and conn.execute(
        "SELECT 1 FROM job_sources WHERE job_id=%s AND on_board AND source_id NOT LIKE 'web:%%' LIMIT 1",
        (match["id"],)).fetchone()
    if match and (active_board or match["id"] != native):
        job_id = match["id"]
        if match["status"] != "Not applied yet":
            remember_identities(conn, job_id, [key for key in keys if key not in copies])
            return job_id, False, "tracked"
        if active_board or suppression == "known":
            remember_identities(conn, job_id, [key for key in keys if key not in copies])
            record_run_posting(conn, run_id, job_id, "reused")
            return job_id, False, "verified"
        queued = version_posting(conn, {**posting, "key": match["key"]}, profile, mode, run_id)
        index_posting(conn, job_id, keys)
        return job_id, queued, "verified"
    if suppression == "known":
        return None, False, suppression
    conn.execute("UPDATE jobs SET duplicate_of=NULL WHERE id=%s AND duplicate_of IS NOT NULL", (native,))
    queued = version_posting(conn, posting, profile, mode, run_id)
    index_posting(conn, native, keys)
    return native, queued, suppression or "verified"


def record_status(conn, job_id: str, status: str) -> bool:
    """Set a job's application status, logging an event only when it changes. False if the job is unknown."""
    old = conn.execute("SELECT status FROM jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if old is None:
        return False
    if old["status"] != status:
        conn.execute("UPDATE jobs SET status=%s WHERE id=%s", (status, job_id))
        conn.execute("INSERT INTO application_events(job_id,status) VALUES (%s,%s)", (job_id, status))
    return True


def settle_run(conn, run_id, *, collected=False):
    """Close a collected run once its assessments finish: screening, then complete or partial."""
    row = conn.execute("SELECT sources,state,kind FROM runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone()
    # A run interrupted during collection is queued again. Its assessments must not close it.
    if not row or not (collected or row["state"] == "screening"):
        return
    pending = conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state IN ('queued','running') LIMIT 1", (run_id,),
    ).fetchone()
    failures = not row["sources"] or any(x.get("state") == "error" for x in row["sources"])
    failures |= bool(conn.execute(
        """SELECT 1 FROM discovery_leads WHERE run_id=%s
           AND (state='board_unavailable' OR (%s AND state='unverified')) LIMIT 1""",
        (run_id, row["kind"] == "links"),
    ).fetchone())
    failures |= bool(conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state='error' LIMIT 1", (run_id,),
    ).fetchone())
    state = "screening" if pending else ("partial" if failures else "complete")
    conn.execute(
        "UPDATE runs SET state=%s,finished_at=CASE WHEN %s THEN NULL ELSE now() END,error=%s WHERE id=%s",
        (state, bool(pending), "Some sources or assessments failed." if failures else None, run_id),
    )


def record_presence(conn, source_id: str, job_ids: list[str], *, complete=False):
    if complete:
        conn.execute(
            """UPDATE job_sources SET on_board=false
               WHERE source_id=%s AND on_board AND NOT (job_id = ANY(%s))""",
            (source_id, job_ids),
        )
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO job_sources(job_id,source_id) VALUES (%s,%s)
               ON CONFLICT (job_id,source_id) DO UPDATE SET on_board=true,last_seen_at=now()""",
            [(job_id, source_id) for job_id in job_ids],
        )
