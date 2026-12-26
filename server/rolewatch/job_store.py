"""A workspace's jobs: ingesting postings, queueing their screening, and recording decisions."""
import re
from urllib.parse import parse_qsl, urlsplit

from psycopg.types.json import Jsonb

from .boards import FEEDS, ats_lead, url_identity_key, workday
from .boards.feeds import workable_shortlink_path
from .config import RESULT_SALT
from .criteria import criteria_from
from . import content_hash, index_version
from . import index_text
from .posting_facts import PostingFacts
from .queues import PROFILE_DIGEST, SCREENING_INPUT, SCREENING_TEXT
from .employer_names import employer_key
from .text import text_key
from .workspace_store import employer_blocked

# Bump when the completed assessment needs to change.
POLICY = "2026-12-main-work"
# A job no person acted on.
UNTOUCHED = """j.status='Not applied yet' AND j.next_action IS NULL AND j.restore_override IS NULL
    AND NOT EXISTS (SELECT FROM application_events e WHERE (e.workspace_id,e.job_id)=(j.workspace_id,j.id))
    AND NOT EXISTS (SELECT FROM decision_feedback d WHERE (d.workspace_id,d.job_id)=(j.workspace_id,j.id))
    AND NOT EXISTS (SELECT FROM application_skill_analysis s WHERE (s.workspace_id,s.job_id)=(j.workspace_id,j.id))
    AND NOT EXISTS (SELECT FROM assessments a WHERE (a.workspace_id,a.job_id)=(j.workspace_id,j.id)
                    AND a.result->>'reviewed_by_user'='true')"""
INTERVIEW_STAGES = ("Interviewing", "Technical interview", "Final interview")
APPLICATION_STAGES = ("Submitted", "Recruiter screen", *INTERVIEW_STAGES, "Offer")
UNKNOWN_APPLICATION_STAGE = "Stage unknown"
CLOSED_APPLICATION_STATUSES = ("Rejected", "Declined")
APPLIED_STATUSES = (*APPLICATION_STAGES, *CLOSED_APPLICATION_STATUSES)
REQUESTED_SEARCH = "({run}.kind='search' AND {run}.scheduled_for IS NULL) IS TRUE"
RETRYABLE_ASSESSMENT_STATES = ("error", "superseded", "cancelled")
MAX_ASSESSMENT_ATTEMPTS = 3
STATUSES = (
    "Not applied yet", "Decided not to apply", *APPLIED_STATUSES, UNKNOWN_APPLICATION_STAGE,
)

# Undo follows the previous decision for the job. Remove both status transitions in each pair.
UNDONE_DECISION_EVENTS = """
    SELECT u.job_id, undone.id
    FROM decision_feedback u
    JOIN LATERAL (
        SELECT event_id FROM decision_feedback WHERE job_id=u.job_id AND id<u.id ORDER BY id DESC LIMIT 1
    ) target ON true
    CROSS JOIN LATERAL (VALUES (u.event_id), (target.event_id)) undone(id)
    WHERE u.action='undo' AND u.source IN ('review','skipped') AND undone.id IS NOT NULL
"""


def posting_id(posting: dict) -> str:
    return content_hash.digest(posting["key"])[:24]


def identity_keys(posting):
    """Strong opening aliases: the exact requisition and the normalized application link."""
    company = text_key(posting.get("company"))
    title = text_key(posting.get("title"))
    keys = set()
    kind = posting.get("key", "").partition(":")[0]
    for field in ("url", "application_url"):
        url = posting.get(field)
        # A feed ad's employer link can change to another requisition, so it joins the employer's posting only
        # through the publisher lookup (index_store._linked_opening), never as an alias that could merge two openings.
        if not url or field == "application_url" and kind in FEEDS:
            continue
        lead = ats_lead(url)
        try:
            parts = urlsplit(url)
            path = parts.path.rstrip("/")
            shortlink = workable_shortlink_path(parts)
            # Employer pages may link every opening to the same application form.
            if kind == "web" and field == "application_url" and not (lead or shortlink):
                continue
            uuid_path = path.removesuffix("/application").rstrip("/")
            uuid = re.search(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", uuid_path, re.I)
            if uuid and company and title:
                keys.add("uuid:" + content_hash.digest([uuid.group(1).lower(), company, title]))
        except ValueError:
            continue
        if lead:
            keys.add(url_identity_key(url))
            continue
        try:
            host = parts.hostname or ""
            query = sorted((name, value) for name, value in parse_qsl(parts.query)
                           if not name.lower().startswith("utm_") and name.lower() not in ("ref", "source", "trk"))
        except ValueError:
            continue
        if parts.scheme == "https" and host and parts.path not in ("", "/"):
            # A prior sighting may retain either alias after the board stops returning the link.
            paths = (shortlink, shortlink + "/apply") if shortlink else (path,)
            keys.update("url:" + content_hash.digest([host, path, query, company, title]) for path in paths)
    return sorted(keys)


def review_fingerprint(posting, facts, pay):
    """Identify equivalent ads. The fit step marks an ad's generic text when it has one; the inbox groups ads by their
    text (api_jobs.review_ads)."""
    lead = ats_lead(posting.get("url"))
    if not lead:
        return None
    board, _ = lead
    raw = posting["raw"] if isinstance(posting.get("raw"), dict) else {}
    description = " ".join((posting.get("description") or "").split())
    if len(description) < 180 or len(set(description.split())) < 25:
        return None
    body_key = content_hash.digest(description.casefold())
    title = re.findall(r"[\w+#]+", (posting.get("title") or "").casefold())
    company = text_key(posting.get("company"))
    if not company or not title:
        return None
    categories = raw["categories"] if isinstance(raw.get("categories"), dict) else {}
    hiring_areas = sorted({content_hash.digest(claim.value.hiring_area) for claim in facts.work_options.claims
                           if claim.value.hiring_area})
    terms_key = content_hash.digest([
        board["url"], company, title,
        raw.get("department") or categories.get("department"), raw.get("team") or categories.get("team"),
        # The empty slot held a pay cap. It keeps the fingerprints saved before it went.
        sorted({claim.value for claim in facts.employment_types.claims}) or None, pay, None,
        hiring_areas,
    ])
    return f"{terms_key}:{body_key}"


# The date an ad says it went up, as `Posted On: 15-12-2026` or `Date Posted: November 25, 2026`. Only a labelled date
# counts, since another one can be the day the job starts.
_POSTING_DATE = re.compile(r"""\b(?:(?:date\s+)?post(?:ed|ing)(?:\s+(?:on|date))?|date\s+of\s+posting)\s*(?:[:-]\s*)?
    (?:\d{1,4}[-/.]\d{1,2}[-/.]\d{2,4}|[a-z]{3,9}\.?\s\d{1,2},?\s\d{4}|\d{1,2}\s[a-z]{3,9},?\s\d{4})\b""", re.I | re.X)


def undated_digest(description):
    """The digest of a text without the date it was posted, or None when it states none: a repost changes only that."""
    undated = _POSTING_DATE.sub("", description)
    return index_text.digest(undated) if undated != description else None


def posting_employer_key(posting: dict) -> str:
    """The registry key of a posting's employer: the one an index posting carries, whatever name it shows."""
    return posting.get("employer_key") or employer_key(posting.get("company"))


ASSESSMENT_POSTING_METADATA = {index_version.INDEX_BOARD_VERSION}


def assessment_posting_metadata(posting):
    # The Workday page check follows a specific source version, even when two listings have identical screening text.
    return set() if WORKDAY_PAGE in posting else ASSESSMENT_POSTING_METADATA


# Fields saved with a posting that screening never reads, a pay cap among them in inputs saved before December 2026.
# A change to one alone needs no new screening.
CARD_ONLY = {"countries", "url", "application_url", "workplace", "salary", "salary_cap"}


def screening_content(posting: dict, employer: str | None = None) -> dict:
    """The posting content a saved assessment answered. The employer counts by its registry key, which an assessment
    saves beside its input: the registry's better name for an employer, as `LinkedIn Job Wrapping` for
    `artefactlinkedin`, is no new content. Inputs saved before the key fall back to their company's key."""
    content = {key: value for key, value in posting.items()
               if key not in assessment_posting_metadata(posting) | CARD_ONLY}
    if "company" in content:
        content["company"] = employer or employer_key(content["company"])
    for key in ("location", "location_evidence"):
        if key in content:
            content[key] = sorted({text.strip() for text in content[key].split("|") if text.strip()})
    return content


def screening_profile(profile: dict) -> dict:
    criteria = criteria_from(profile)
    # Retain the null slot in the hash material used by existing assessments.
    criteria["salary_target"] = None
    # Keep the code-only pay period out of the snapshot and assessment version. Target levels stay: the rank step
    # reads them.
    del criteria["pay_period"]
    for field in ("titles", "skills", "avoid", "avoid_required_duties", "authorized", "employer_locations", "excluded_posting_languages", "employment_types",
                  "work_arrangements"):
        criteria[field] = sorted(criteria[field], key=str.casefold)
    saved = {key: value for key, value in profile.items() if key != "resume"}
    return {**saved, "criteria": criteria}


def assessment_version(posting, profile, policy):
    material = {key: value for key, value in posting.items() if key not in assessment_posting_metadata(posting)}
    return content_hash.digest([material, profile, policy, "model", RESULT_SALT])


def queue_assessment(conn, version, job_id, run_id, envelope, *, priority_requested=False):
    """Queue the assessment with references to the saved profile, the description's text, which the job it screens
    already names, and the index's board facts. It joins the queue where its run stands."""
    posting = envelope["posting"]
    description = posting.get("description")
    envelope = {**envelope, "posting": {key: value for key, value in posting.items()
                                         if key not in ("description", "board_facts")}}
    profile_digest = PROFILE_DIGEST.format("%(profile)s::jsonb")
    return conn.execute(
        f"""WITH profile AS (
               INSERT INTO screening_profiles(digest,profile) VALUES ({profile_digest},%(profile)s) ON CONFLICT DO NOTHING
           )
           INSERT INTO assessments(version,job_id,run_id,input,description_digest,priority_requested,recheck,queued_at)
           SELECT %(version)s,%(job_id)s,r.id,
                  %(envelope)s::jsonb || jsonb_build_object('profile_digest',{profile_digest}),%(description)s::bytea,
                  %(priority)s OR {REQUESTED_SEARCH.format(run='r')},
                  EXISTS (SELECT FROM assessments prior WHERE prior.job_id=%(job_id)s AND prior.version<>%(version)s
                            AND prior.result IS NOT NULL),
                  COALESCE(r.created_at,now())
           FROM (SELECT) queued LEFT JOIN runs r ON r.id=%(run_id)s
           ON CONFLICT (workspace_id,version) DO UPDATE SET state='queued',
               run_id=excluded.run_id,
               attempts=CASE WHEN assessments.state='superseded' THEN assessments.attempts ELSE 0 END,
               error=CASE WHEN assessments.state='superseded' THEN assessments.error END,
               retry_at=CASE WHEN assessments.state='superseded' THEN assessments.retry_at END,
               budget_deferred=(assessments.state='superseded' AND assessments.budget_deferred),
               input=COALESCE(assessments.input,excluded.input),description_digest=excluded.description_digest,
               priority_requested=excluded.priority_requested,recheck=excluded.recheck,queued_at=excluded.queued_at
           WHERE (assessments.state=ANY(%(retryable)s) OR ({WORKDAY_READY_RETRY}))
             AND (assessments.state<>'superseded' OR assessments.attempts<%(max_attempts)s) RETURNING version""",
        {"version": version, "job_id": job_id, "run_id": run_id, "profile": Jsonb(envelope["profile"]),
         "envelope": Jsonb({key: value for key, value in envelope.items() if key != "profile"}),
         "description": None if description is None else index_text.digest(description),
         "retryable": list(RETRYABLE_ASSESSMENT_STATES), "priority": priority_requested,
         "max_attempts": MAX_ASSESSMENT_ATTEMPTS, "page_ready": workday_page_ready(posting)},
    ).fetchone() is not None


def replace_assessment(conn, job_id, previous, version):
    """Switch the locked job to its desired check, revoke the old attempt and drop the inputs of the checks the job
    no longer names, in the same transaction. A later request for one of them reconstructs its input."""
    conn.execute("""
        UPDATE jobs j SET current_version=%s,previous_assessment_version=COALESCE((
            SELECT a.version FROM assessments a
            WHERE (a.workspace_id,a.version)=(j.workspace_id,j.current_version)
              AND a.result IS NOT NULL AND a.state='complete'
        ),j.previous_assessment_version)
        WHERE j.id=%s
    """, (version, job_id))
    supersede_assessment(conn, previous)
    conn.execute("""
        UPDATE assessments a SET input=NULL,description_digest=NULL FROM jobs j
        WHERE j.id=%s AND a.job_id=j.id AND a.input IS NOT NULL AND a.state IN ('cancelled','superseded')
          AND a.version<>j.current_version AND a.version IS DISTINCT FROM j.previous_assessment_version
    """, (job_id,))


def supersede_assessment(conn, version):
    conn.execute("""UPDATE assessments SET state='superseded',worker_id=NULL,claim_id=NULL
                    WHERE version=%s AND state IN ('queued','running')""", (version,))


def screening_inputs(conn, rows, key="input"):
    """Put the description back in each row's saved input, selected with SCREENING_INPUT and SCREENING_TEXT."""
    for row in rows:
        if (body := row.pop("description_body")) is not None:
            row[key]["posting"]["description"] = index_text.decode(conn, bytes(body))
    return rows


def board_kind(posting, lead):
    return lead[0]["kind"] if lead else posting["key"].split(":", 1)[0]


def with_board_facts(posting, *, conn=None):
    """A posting with the facts its board states in the index: at the version it names, or at the one listed now when
    the index dropped that. Raises LookupError when the index holds neither."""
    board = posting.get("board_facts")
    if board is None:
        params = {"version": posting.get(index_version.INDEX_BOARD_VERSION), "key": workday.native_key(posting)}
        row = conn.execute(index_version.workspace_version("v.posting,v.facts", "%(version)s", "%(key)s"), params).fetchone()
        if row is None:
            raise LookupError(f"Index version {params['version']} of {posting['key']} not found")
        source_key = index_text.unpack(conn, row["posting"])["key"]
        if source_key.startswith("workday:") and source_key != posting["key"]:
            posting = {**posting, workday.SOURCE_POSTING_KEY: source_key}
        if row["board_version"] is None and workday.native_key(posting).startswith("workday:"):
            # Keep this snapshot identifiable as obsolete. Maintenance will rescreen the full current listing.
            return {**posting, "board_facts": PostingFacts().model_dump(mode="json")}
        board = index_text.unpack(conn, row["facts"])
        posting = {**posting, index_version.INDEX_BOARD_VERSION: row["board_version"]}
    return {**posting, "board_facts": PostingFacts.model_validate(board).model_dump(mode="json")}


def screening_posting(posting, *, conn=None):
    # Raw ATS representations include display markup and volatile fetch metadata. The employer key only finds the job's
    # employer, which its company already names.
    material = with_board_facts({key: value for key, value in posting.items()
                                 if key not in ("raw", "employer_key", WORKDAY_PAGE)}, conn=conn)
    version = material[index_version.INDEX_BOARD_VERSION]
    if conn is None or not workday.needs_detail(material, material["board_facts"]):
        return material
    row = conn.execute("""SELECT page->>'detail_digest' AS digest FROM rolewatch_index.workday_details
                           WHERE version=%s AND expires_at>now()""", (version,)).fetchone()
    return {**material, WORKDAY_PAGE: (row["digest"] if row else None) or "pending"}


# An unverified Workday listing starts pending. Its verified page contributes a digest when available.
WORKDAY_PAGE = "workday_page"
WORKDAY_READY_RETRY = """%(page_ready)s AND assessments.state='complete'
    AND assessments.result ? 'detail_pending'"""


def workday_page_ready(posting):
    return posting.get(WORKDAY_PAGE) not in (None, "pending", "unavailable")


def request_workday_pages(conn, versions):
    conn.execute("""INSERT INTO rolewatch_index.workday_details AS d(version)
                    SELECT DISTINCT version FROM unnest(%s::text[]) AS requested(version)
                    ON CONFLICT(version) DO UPDATE SET due_at=now(),failures=0,page=NULL,expires_at=DEFAULT
                    WHERE d.expires_at<=now()""", (versions,))


def screening_envelope(posting, profile, *, conn=None):
    return {"posting": screening_posting(posting, conn=conn), "profile": screening_profile(profile), "policy": POLICY}


# What a job keeps of its posting beside its own columns: what its card shows, with the work mode and pay
# version_posting reads from the facts. Its opening has the rest.
JOB_POSTING_FIELDS = ("key", index_version.INDEX_BOARD_VERSION, "location", "location_evidence", "application_url")
PAY_PERIODS = {"annual": "year", "monthly": "month", "weekly": "week", "daily": "day", "hourly": "hour"}


def _pay_label(pay):
    low, high = (value and f"{value.normalize():,f}" for value in (pay.minimum, pay.maximum))
    if low and high:
        amount = low if low == high else f"{low} – {high}"
    else:
        amount = f"Up to {high}" if high else f"From {low}"
    return (f"{pay.currency} {amount}" + (f" per {PAY_PERIODS[pay.period]}" if pay.period else "")
            + (f" ({', '.join(pay.market)})" if pay.market else ""))


def card_pay(posting, facts):
    """The pay a posting's card shows: the board's own words, else the amounts its facts state."""
    words = posting.get("salary")
    if words and words != "Not disclosed":
        return words
    return " | ".join(dict.fromkeys(_pay_label(claim.value) for claim in facts.pay.claims)) or None


def card_workplace(facts):
    """The work mode the board states, when it offers only one."""
    modes = {claim.value.mode for claim in facts.work_options.claims} - {None}
    return modes.pop() if len(modes) == 1 else None


JOB_TEXT = index_text.body_of("j.description_digest")
# The publish date a board payload states, kept on the job row: an index posting's payload stays with its version.
PUBLISHED_AT = "COALESCE(%(dates)s::jsonb->>'publishedAt', %(dates)s::jsonb->>'first_published')"


def _save_job_card(conn, current, card, *, job_id, version, dates):
    """Refresh the card independently of the assessment. Return the version the job currently names."""
    if current and current["posting_published"] == current["next_published"] and all(
            current[key] == value for key, value in card.items()):
        return current["current_version"]
    return conn.execute(
        f"""INSERT INTO jobs(id,title,company,employer_key,url,current_version,posting,description_digest,
                             undated_digest,posting_published,review_fingerprint)
           VALUES (%(id)s,%(title)s,%(company)s,%(employer_key)s,%(url)s,%(version)s,%(posting)s,
                   %(description_digest)s,%(undated_digest)s,{PUBLISHED_AT},%(review_fingerprint)s)
           ON CONFLICT (workspace_id,id) DO UPDATE SET title=excluded.title,company=excluded.company,
           employer_key=excluded.employer_key,url=excluded.url,posting=excluded.posting,
           description_digest=excluded.description_digest,undated_digest=excluded.undated_digest,
           posting_published=COALESCE(excluded.posting_published,jobs.posting_published),
           review_fingerprint=excluded.review_fingerprint
           RETURNING current_version""",
        {**card, "id": job_id, "version": version, "posting": Jsonb(card["posting"]), "dates": dates},
    ).fetchone()["current_version"]


def version_posting(conn, posting: dict, profile: dict, run_id) -> bool:
    """Refresh the job card and queue screening when the current assessment cannot be reused."""
    job_id = posting_id(posting)
    raw = posting.get("raw") or {}
    dates = Jsonb({key: raw.get(key) for key in ("publishedAt", "first_published")})
    current = conn.execute(f"""SELECT current_version,previous_assessment_version,status,title,company,employer_key,
                                      url,posting,description_digest,undated_digest,review_fingerprint,
                                      posting_published,
                                      COALESCE({PUBLISHED_AT},posting_published) AS next_published
                               FROM jobs WHERE id=%(id)s FOR UPDATE""", {"id": job_id, "dates": dates}).fetchone()
    decided = current is not None and current["status"] != "Not applied yet"
    if decided and current["posting"].get("tracker_import") is True:
        return False
    facts = PostingFacts.model_validate(posting["board_facts"])
    pay = card_pay(posting, facts) or "Not disclosed"
    fingerprint = review_fingerprint(posting, facts, pay)
    employer = posting_employer_key(posting)
    if decided:
        # Keep both links that belonged to the posting the person acted on.
        posting = posting | {"url": current["url"], "application_url": current["posting"].get("application_url")}
        version = current["current_version"]
    else:
        envelope = screening_envelope(posting, profile, conn=conn)
        material, profile = envelope["posting"], envelope["profile"]
        version = assessment_version(material, profile, POLICY)
        if fingerprint:
            envelope["review_fingerprint"] = fingerprint
        envelope["employer_key"] = employer
    stored = ({key: posting[key] for key in JOB_POSTING_FIELDS if key in posting}
              | {"workplace": card_workplace(facts), "salary": pay})
    description = index_text.digest(posting["description"])
    # The locked job already protects this text through its foreign key.
    if not current or current["description_digest"] != description:
        index_text.save(conn, [posting["description"]])
    card = {"title": posting["title"], "company": posting["company"], "employer_key": employer,
            "url": posting["url"], "posting": stored, "description_digest": description,
            "undated_digest": undated_digest(posting["description"]), "review_fingerprint": fingerprint}
    current_version = _save_job_card(conn, current, card, job_id=job_id, version=version, dates=dates)
    if decided:
        return False
    if current and current_version == version:
        existing = conn.execute(f"""SELECT state,({WORKDAY_READY_RETRY}) AS detail_retry
            FROM assessments WHERE version=%(version)s""",
            {"version": version, "page_ready": workday_page_ready(material)}).fetchone()
        if existing:
            return ((existing["detail_retry"] or existing["state"] in RETRYABLE_ASSESSMENT_STATES)
                    and queue_assessment(conn, version, job_id, run_id, envelope))
    if current:
        previous = conn.execute(f"""SELECT version,{SCREENING_INPUT} AS input,{SCREENING_TEXT} AS description_body,
                                           state,result FROM assessments a
                                    WHERE job_id=%s AND version IN (%s,%s)
                                    AND input->>'policy'=%s
                                    AND state IN ('queued','running','complete')
                                    ORDER BY (version=%s) DESC LIMIT 1""",
                                (job_id, current_version, current["previous_assessment_version"], POLICY, current_version)).fetchone()
        if previous:
            screening_inputs(conn, [previous])
            old_posting, old_profile = previous["input"]["posting"], previous["input"]["profile"]
            try:
                old_posting = with_board_facts(old_posting, conn=conn)
            except LookupError:  # The index no longer holds the version needed to rebuild the context.
                old_posting = None
            if old_posting is not None and assessment_version(old_posting, old_profile, POLICY) == previous["version"]:
                previous_result = previous["result"] or {}
                conflict = (previous["input"].get("preference_conflict") if previous["state"] in ("queued", "running")
                            else previous_result.get("preference_conflict"))
                if conflict and old_posting.get("description") == material.get("description"):
                    envelope["preference_conflict"] = conflict
                reusable = old_profile == profile or (
                    old_profile.get("criteria") == profile["criteria"]
                    and previous["state"] == "complete"
                    and previous_result.get("outcome") == "excluded"
                    and previous_result.get("exclusion_basis") == "criteria"
                )
                if (previous["version"] == current_version and reusable
                        and screening_content(old_posting, previous["input"].get("employer_key"))
                        == screening_content(material, employer)):
                    return False
    inserted = queue_assessment(conn, version, job_id, run_id, envelope)
    if current_version != version:
        replace_assessment(conn, job_id, current_version, version)
    return inserted


def as_job(posting, key):
    """An opening's posting under the key its job started with. The job keeps its identity, and its checks, whichever
    board lists the opening now."""
    if posting["key"] == key:
        return posting
    if posting["key"].startswith("workday:"):
        posting = {**posting, workday.SOURCE_POSTING_KEY: posting["key"]}
    return {**posting, "key": key}


def ingest_posting(conn, opening, profile, run_id, *, ranked=False):
    """Save a shared opening as the workspace's one job for it, and report the job and whether it queued screening.
    The job of a posting the index moved to another opening follows it, and a decision saved before the index held
    the opening is found by its link."""
    posting = opening["posting"]
    job = conn.execute("""SELECT id,status,opening_id,ranked,posting->>'key' AS key FROM jobs
                          WHERE opening_id=%(opening)s OR id=%(native)s OR (opening_id IS NULL AND url=%(url)s)
                          ORDER BY (opening_id=%(opening)s) IS TRUE DESC,id=%(native)s DESC,id LIMIT 1 FOR UPDATE""",
                       {"opening": opening["id"], "native": posting_id(posting), "url": posting["url"]}).fetchone()
    decided = job is not None and job["status"] != "Not applied yet"
    # A tracked application still gets posting updates after the employer is blocked.
    if not decided and employer_blocked(conn, [posting_employer_key(posting)]):
        return None, False
    # A decided job shows the posting it was decided on, so another board's listing changes nothing.
    queued = (False if decided and job["key"] != posting["key"]
              else version_posting(conn, as_job(posting, job["key"]) if job else posting, profile, run_id))
    job_id = job["id"] if job else posting_id(posting)
    if job is None or job["opening_id"] != opening["id"] or (ranked and not job["ranked"]):
        conn.execute("UPDATE jobs SET opening_id=%s,ranked=ranked OR %s WHERE id=%s", (opening["id"], ranked, job_id))
        # The job now holds a key-share lock on its opening, so a crawl closing that one has committed or will see the job.
        conn.execute("""UPDATE jobs SET live=o.state='open' FROM rolewatch_index.openings o
                        WHERE o.id=jobs.opening_id AND jobs.id=%s""", (job_id,))
    return job_id, queued


# The digest of the version an opening `o` shows, as a job names it.
SHOWN_VERSION = f"(SELECT {index_version.VERSION} FROM rolewatch_index.posting_versions v WHERE v.id=o.current_version_id)"


def revise_inboxes(conn, workspaces):
    """Bump each affected workspace's revision, taking the locks in workspace order."""
    if workspaces:
        conn.execute("""
            WITH locked AS (
                SELECT workspace_id FROM inbox_revision WHERE workspace_id=ANY(%s)
                ORDER BY workspace_id FOR NO KEY UPDATE
            )
            UPDATE inbox_revision r SET revision=revision+1 FROM locked
            WHERE r.workspace_id=locked.workspace_id
        """, (sorted(workspaces),))


def keep_one_job(conn, opening_ids, *, shown=SHOWN_VERSION, revisions=None):
    """Leave each workspace one job for each of these openings: the one with a decision, else one a person acted on,
    else one already screened, on the posting the opening shows if it can. A copy no person acted on goes with its
    checks, and any other stays as history."""
    # A decision locks its job, so one made meanwhile is seen here.
    conn.execute("SELECT 1 FROM jobs WHERE opening_id=ANY(%s) ORDER BY workspace_id,id FOR UPDATE", (opening_ids,))
    affected = conn.execute(f"""
        WITH openings AS (
            SELECT j.workspace_id,j.id,{UNTOUCHED} AS untouched,
                   bool_or(j.ranked) OVER (PARTITION BY j.workspace_id,j.opening_id) AS ranked,
                   row_number() OVER (PARTITION BY j.workspace_id,j.opening_id ORDER BY
                       j.status='Not applied yet',j.status='Decided not to apply',({UNTOUCHED}),NOT EXISTS (
                           SELECT FROM assessments a WHERE (a.workspace_id,a.version)=(j.workspace_id,j.current_version)
                           AND a.state='complete'),
                       j.posting->>'index_board_version' IS DISTINCT FROM {shown},j.id)=1 AS kept
            FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id WHERE j.opening_id=ANY(%s)
        ), kept AS (
            UPDATE jobs j SET ranked=true FROM openings o
            WHERE (j.workspace_id,j.id)=(o.workspace_id,o.id) AND o.kept AND o.ranked AND NOT j.ranked
        ), history AS (
            UPDATE jobs j SET opening_id=NULL FROM openings o
            WHERE (j.workspace_id,j.id)=(o.workspace_id,o.id) AND NOT o.kept AND NOT o.untouched
        ), checks AS (
            DELETE FROM assessments a USING openings o
            WHERE (a.workspace_id,a.job_id)=(o.workspace_id,o.id) AND NOT o.kept AND o.untouched
        ), removed AS (
            DELETE FROM jobs j USING openings o
            WHERE (j.workspace_id,j.id)=(o.workspace_id,o.id) AND NOT o.kept AND o.untouched
        )
        SELECT DISTINCT workspace_id FROM openings WHERE NOT kept""", (opening_ids,))
    workspaces = {row["workspace_id"] for row in affected}
    if revisions is None:
        revise_inboxes(conn, workspaces)
    else:
        revisions.update(workspaces)


_USE_CURRENT_STAGE = object()


def record_status(conn, job_id: str, status: str, *, closed_at_stage=_USE_CURRENT_STAGE) -> int | None:
    """Set a job's application status and return the ID of any new event."""
    old = conn.execute("SELECT status FROM jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if old is None:
        return None
    previous_status = old["status"]
    previous_stage = None
    if status in CLOSED_APPLICATION_STATUSES:
        if previous_status in APPLICATION_STAGES:
            previous_stage = previous_status
        elif previous_status in CLOSED_APPLICATION_STATUSES:
            previous_event = conn.execute("""SELECT closed_at_stage FROM application_events
                WHERE job_id=%s AND status=%s ORDER BY id DESC LIMIT 1""", (job_id, previous_status)).fetchone()
            previous_stage = previous_event["closed_at_stage"] if previous_event else None
        if closed_at_stage is _USE_CURRENT_STAGE:
            closed_at_stage = previous_stage
    else:
        closed_at_stage = None
    if previous_status == status and previous_stage == closed_at_stage:
        return None
    if previous_status != status and status == "Not applied yet":
        conn.execute("""UPDATE jobs SET status=%s, posting_clicked_at=NULL,
                        application_prompt_dismissed=false WHERE id=%s""", (status, job_id))
    elif previous_status != status:
        conn.execute("UPDATE jobs SET status=%s WHERE id=%s", (status, job_id))
    return conn.execute(
        "INSERT INTO application_events(job_id,status,closed_at_stage) VALUES (%s,%s,%s) RETURNING id",
        (job_id, status, closed_at_stage),
    ).fetchone()["id"]
