"""Shared predicates for jobs and assessment queues."""

from . import index_text
from .eligibility import LOCATION_CRITERIA

CANONICAL_JOB = "j.duplicate_of IS NULL"

# JOBS exposes j for the job, a for the displayed result, and current_assessment for the desired check.
# The worker supplies its own a when evaluating the current assessment.
JOBS = """FROM jobs j
LEFT JOIN assessments current_assessment ON current_assessment.version = j.current_version
    AND current_assessment.workspace_id = j.workspace_id
LEFT JOIN assessments a ON a.version = CASE
    WHEN current_assessment.state = 'cancelled' THEN j.previous_assessment_version
    WHEN current_assessment.state IN ('queued', 'running', 'review', 'error', 'superseded')
        THEN COALESCE(j.previous_assessment_version, j.current_version)
    ELSE j.current_version
END AND a.workspace_id = j.workspace_id"""

# The index crawl keeps the posting state of every job it is linked to.
INDEX_TRACKED = "EXISTS (SELECT FROM index_job_openings x WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id))"
# The index openings a job links to, followed through merges to the opening that carries them now.
JOB_OPENINGS = """WITH RECURSIVE lineage(id,state,merged_into,closed_at,employer_key,ranked) AS (
            SELECT o.id,o.state,o.merged_into,o.closed_at,o.employer_key,x.ranked
            FROM index_job_openings x JOIN rolewatch_index.openings o ON o.id=x.opening_id
            WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id)
            UNION ALL
            SELECT o.id,o.state,o.merged_into,o.closed_at,o.employer_key,l.ranked
            FROM lineage l JOIN rolewatch_index.openings o ON o.id=l.merged_into
            WHERE l.state='merged'
        )"""
LINKED_WORKDAY_KEY = f"""({JOB_OPENINGS}
    SELECT p.posting_key FROM lineage l
    JOIN rolewatch_index.posting_presence p ON p.opening_id=l.id AND p.present
    JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
    WHERE l.state='open' AND p.posting_key LIKE 'workday:%%' AND v.posting->>'url'=j.url
    ORDER BY p.source_id LIMIT 1)"""
# A company the workspace covers, `c`, holds an opening by its registry key or by the board the workspace gave for it.
COVERS = """(c.key={employer_key} OR EXISTS (SELECT FROM rolewatch_index.posting_presence p
    WHERE p.opening_id={opening_id} AND p.source_id=c.source_id AND p.present))"""
# An opening below a search's ranking cut stays while the person decided on it or covers its company.
ON_BOARD = f"""EXISTS ({JOB_OPENINGS}
        SELECT FROM lineage l WHERE l.state='open' AND (l.ranked OR j.status<>'Not applied yet' OR EXISTS (
            SELECT FROM covered_companies c
            WHERE c.workspace_id=j.workspace_id AND {COVERS.format(employer_key="l.employer_key", opening_id="l.id")}
        )))"""
# An application's posting is gone: the index tracked it and no longer lists it. Nothing says when an untracked one left.
POSTING_CLOSED = f"NOT {ON_BOARD} AND {INDEX_TRACKED}"
AWAITING_DECISION = "j.status = 'Not applied yet'"
DECIDED = f"NOT ({AWAITING_DECISION})"
SKIPPED = "j.status = 'Decided not to apply'"
APPLICATIONS = f"{DECIDED} AND NOT ({SKIPPED})"
OPEN = f"{AWAITING_DECISION} AND {ON_BOARD}"
INBOX_CANDIDATE = f"""{AWAITING_DECISION}
    AND ({ON_BOARD} OR j.restore_override->>'restored_from' = 'skipped')"""
AUTOMATED = "j.restore_override IS NULL AND COALESCE(a.result->>'reviewed_by_user', 'false') <> 'true'"
LOCATION_SCOPE = "a.result->>'location_scope'"
POSTING_UNVERIFIED = "(a.result ? 'detail_pending')"
WORKDAY_REPLACEMENT_PENDING = """(current_assessment.state IN ('queued','running','error')
    AND current_assessment.input #>> '{posting,workday_page}' IS NOT NULL)"""
# An assessment saves its profile once per workspace, by digest, instead of a copy in every input.
PROFILE_DIGEST = "encode(sha256(convert_to(({})::text,'UTF8')),'hex')"
# The input the screening graph reads: the saved envelope with its profile.
SCREENING_INPUT = """(a.input - 'profile_digest' || jsonb_build_object('profile', (
    SELECT p.profile FROM screening_profiles p WHERE p.workspace_id=a.workspace_id AND p.digest=a.input->>'profile_digest')))"""
# The body of the posting description that input leaves out, a shared text (store.screening_inputs puts it back).
SCREENING_TEXT = index_text.body_of("a.description_digest")
MATCH = "a.state='complete' AND a.result->>'outcome' IN ('strong','plausible')"
NOT_BLOCKED = """NOT EXISTS (
    SELECT FROM employer_exclusions e WHERE e.key=j.employer_key
)"""
QUESTION_FACT_ID = "a.result#>>'{profile_question,fact_id}'"
CURRENT_PROFILE_QUESTION = f"""({OPEN}) AND {NOT_BLOCKED} AND {LOCATION_SCOPE} IS DISTINCT FROM 'excluded'
    AND a.version=j.current_version AND a.state='complete' AND a.result->>'outcome'='needs_review'
    AND {QUESTION_FACT_ID} IS NOT NULL AND {POSTING_UNVERIFIED} IS NOT TRUE"""
UNACTED = f"""{INBOX_CANDIDATE} AND {NOT_BLOCKED}
             AND ({LOCATION_SCOPE} IS DISTINCT FROM 'excluded' OR j.restore_override IS NOT NULL)"""
REVIEW_RESULT = """(a.state='review' OR (a.version<>j.current_version AND a.result->>'review_question' IS NOT NULL))"""
REVIEW_PENDING = "current_assessment.state='review'"
ASSESSED = f"(a.state='complete' OR {REVIEW_RESULT})"
# The outcomes that put a job in the inbox.
INBOX_OUTCOMES = ("strong", "plausible", "needs_review")
INBOX_ASSESSMENT = f"""({REVIEW_RESULT}
    OR (a.state='complete' AND a.result->>'outcome' IN {INBOX_OUTCOMES}))"""
NEEDS_REVIEW = f"{UNACTED} AND ({REVIEW_RESULT} OR {REVIEW_PENDING})"
# A cancelled recheck or a manual restore keeps the previous result. An active recheck keeps a location-confirmed
# result visible until the new result arrives.
SHOWN_RESULT = f"""(a.version=j.current_version OR current_assessment.state NOT IN ('queued','running')
    OR COALESCE({LOCATION_SCOPE}='eligible', NOT EXISTS (
        SELECT FROM jsonb_array_elements(a.result->'unknowns') u
        WHERE u->>'criterion' IN {LOCATION_CRITERIA})))"""
TO_REVIEW = f"""{UNACTED} AND (({INBOX_ASSESSMENT} AND {SHOWN_RESULT}
    AND (({POSTING_UNVERIFIED} IS NOT TRUE AND {WORKDAY_REPLACEMENT_PENDING} IS NOT TRUE)
         OR a.result->>'reviewed_by_user'='true')) OR j.restore_override IS NOT NULL)"""
SCREENED_OUT = f"""{OPEN} AND {NOT_BLOCKED} AND {AUTOMATED} AND ({LOCATION_SCOPE}='excluded'
                   OR (a.state='complete' AND a.result->>'outcome'='excluded'))"""
VISIBLE = f"({DECIDED} OR ({TO_REVIEW}))"
# Recommended order fuses two orders by rank: a job at place p of one adds 1/(RECOMMENDED_K + p). 60 is the usual constant.
RECOMMENDED_K = 60
