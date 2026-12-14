"""Shared predicates for jobs and assessment queues."""

from .boards import CASE_INSENSITIVE_KINDS
from .eligibility import LOCATION_CRITERIA

CANONICAL_JOB = "j.duplicate_of IS NULL"
_CASELESS_BOARDS = ",".join(f"'{kind}'" for kind in CASE_INSENSITIVE_KINDS)
SAME_BOARD = f"""i.kind=w.kind AND i.state<>'retired' AND
    (i.url=w.url OR i.kind IN ({_CASELESS_BOARDS}) AND lower(i.url)=lower(w.url))"""
SAME_NATIVE_KEY = f"""(p.posting_key=j.posting->>'key' OR
    i.kind IN ({_CASELESS_BOARDS}) AND lower(p.posting_key)=lower(j.posting->>'key'))"""

# JOBS exposes j for the job, a for the saved result, and current_assessment for the active review.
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

# A watched board's refresh or the index crawl keeps a job's posting state. The index owns every job it is linked to.
INDEX_TRACKED = "EXISTS (SELECT FROM index_job_openings x WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id))"
# The index openings a job links to, followed through merges to the opening that carries them now.
JOB_OPENINGS = """WITH RECURSIVE lineage(id,state,merged_into,closed_at,ranked) AS (
            SELECT o.id,o.state,o.merged_into,o.closed_at,x.ranked
            FROM index_job_openings x JOIN rolewatch_index.openings o ON o.id=x.opening_id
            WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id)
            UNION ALL
            SELECT o.id,o.state,o.merged_into,o.closed_at,l.ranked
            FROM lineage l JOIN rolewatch_index.openings o ON o.id=l.merged_into
            WHERE l.state='merged'
        )"""
ON_BOARD = f"""(EXISTS ({JOB_OPENINGS}
        SELECT FROM lineage l WHERE l.state='open' AND (l.ranked OR j.status<>'Not applied yet' OR EXISTS (
            SELECT FROM rolewatch_index.posting_presence p
            JOIN rolewatch_index.sources i ON i.id=p.source_id
            JOIN sources w ON {SAME_BOARD} AND w.workspace_id=j.workspace_id
            WHERE p.opening_id=l.id AND p.present AND w.watched
        )))
    OR EXISTS (
        SELECT FROM job_sources s WHERE (s.workspace_id,s.job_id)=(j.workspace_id,j.id) AND s.on_board
    ))"""
# An application's posting is gone: nothing shows it open, and the index or a source check says it left.
POSTING_CLOSED = f"""NOT {ON_BOARD}
    AND ({INDEX_TRACKED} OR (EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.last_check_present IS FALSE)
         AND NOT EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.last_check_present IS TRUE)))"""
AWAITING_DECISION = "j.status = 'Not applied yet'"
DECIDED = f"NOT ({AWAITING_DECISION})"
SKIPPED = "j.status = 'Decided not to apply'"
APPLICATIONS = f"{DECIDED} AND NOT ({SKIPPED})"
OPEN = f"{AWAITING_DECISION} AND {ON_BOARD}"
INBOX_CANDIDATE = f"""{AWAITING_DECISION}
    AND ({ON_BOARD} OR j.restore_override->>'restored_from' = 'skipped')"""
AUTOMATED = "j.restore_override IS NULL AND COALESCE(a.result->>'reviewed_by_user', 'false') <> 'true'"
LOCATION_SCOPE = "a.result->>'location_scope'"
# An assessment saves its profile once per workspace, by digest, instead of a copy in every input.
PROFILE_DIGEST = "encode(sha256(convert_to(({})::text,'UTF8')),'hex')"
# The input the screening graph reads: the saved envelope with its profile.
SCREENING_INPUT = """(a.input - 'profile_digest' || jsonb_build_object('profile', (
    SELECT p.profile FROM screening_profiles p WHERE p.workspace_id=a.workspace_id AND p.digest=a.input->>'profile_digest')))"""
MATCH = "a.state='complete' AND a.result->>'outcome' IN ('strong','plausible')"
NOT_BLOCKED = """NOT EXISTS (
    SELECT FROM employer_exclusions e WHERE e.key=j.employer_key
)"""
QUESTION_FACT_ID = "a.result#>>'{profile_question,fact_id}'"
CURRENT_PROFILE_QUESTION = f"""({OPEN}) AND {NOT_BLOCKED} AND {LOCATION_SCOPE} IS DISTINCT FROM 'excluded'
    AND a.version=j.current_version AND a.state='complete' AND a.result->>'outcome'='needs_review'
    AND {QUESTION_FACT_ID} IS NOT NULL"""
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
# While a job's newer check waits, the inbox keeps its earlier result only where that result confirmed the location:
# the newer rules may exclude an unconfirmed one, and a queue can take a day to reach it.
SHOWN_RESULT = f"""(a.version=j.current_version OR current_assessment.state NOT IN ('queued','running') OR NOT EXISTS (
    SELECT FROM jsonb_array_elements(COALESCE(a.result->'unknowns','[]'::jsonb)) unknown
    WHERE unknown->>'criterion' IN {LOCATION_CRITERIA}))"""
TO_REVIEW = f"{UNACTED} AND (({INBOX_ASSESSMENT} AND {SHOWN_RESULT}) OR j.restore_override IS NOT NULL)"
SCREENED_OUT = f"""{OPEN} AND {NOT_BLOCKED} AND {AUTOMATED} AND ({LOCATION_SCOPE}='excluded'
                   OR (a.state='complete' AND a.result->>'outcome'='excluded'))"""
VISIBLE = f"({DECIDED} OR ({TO_REVIEW}))"
