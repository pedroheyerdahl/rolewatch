"""Shared predicates for jobs and assessment queues."""

from . import index_text
from .eligibility import LOCATION_CRITERIA

# JOBS exposes j for the job, a for the displayed result, and current_assessment for the desired check.
# The worker supplies its own a when evaluating the current assessment.
# No COALESCE in the join: row-level security keeps PostgreSQL from looking a row up by an expression that has one, and it
# reads every assessment of the workspace instead.
DISPLAYED_VERSION = """CASE
    WHEN current_assessment.state = 'cancelled' THEN j.previous_assessment_version
    WHEN current_assessment.state IN ('queued', 'running', 'error', 'superseded')
        AND j.previous_assessment_version IS NOT NULL THEN j.previous_assessment_version
    ELSE j.current_version
END"""
JOBS = f"""FROM jobs j
LEFT JOIN assessments current_assessment ON current_assessment.version = j.current_version
    AND current_assessment.workspace_id = j.workspace_id
LEFT JOIN assessments a ON a.version = {DISPLAYED_VERSION} AND a.workspace_id = j.workspace_id"""

# A job is one opening of the shared index. One decided before the index held its opening names none, and so does a
# touched copy of a job that already has the opening.
INDEX_TRACKED = "j.opening_id IS NOT NULL"
# A company the workspace covers, `c`, holds an opening by its registry key or by the board the workspace gave for it.
COVERS = """(c.key={employer_key} OR EXISTS (SELECT FROM rolewatch_index.posting_presence p
    WHERE p.opening_id={opening_id} AND p.source_id=c.source_id AND p.present))"""
# An opening below a search's ranking cut stays while the person decided on it or covers its company. The job says
# whether its opening is open (index_openings.refresh_openings), so an inbox reads no opening for the others.
ON_BOARD = f"""({INDEX_TRACKED} AND j.live AND (j.ranked OR j.status<>'Not applied yet' OR EXISTS (
        SELECT FROM rolewatch_index.openings o JOIN covered_companies c ON c.workspace_id=j.workspace_id
            AND {COVERS.format(employer_key="o.employer_key", opening_id="o.id")}
        WHERE o.id=j.opening_id)))"""
# An application's posting is gone: the index tracked it and no longer lists it. Nothing says when an untracked one left.
POSTING_CLOSED = f"NOT {ON_BOARD} AND {INDEX_TRACKED}"
AWAITING_DECISION = "j.status = 'Not applied yet'"
DECIDED = f"NOT ({AWAITING_DECISION})"
SKIPPED = "j.status = 'Decided not to apply'"
APPLICATIONS = f"{DECIDED} AND NOT ({SKIPPED})"
OPEN = f"{AWAITING_DECISION} AND {ON_BOARD}"
INBOX_CANDIDATE = f"""{AWAITING_DECISION}
    AND ({ON_BOARD} OR j.restore_override->>'restored_from' = 'skipped')"""
# Screening marks a job the first time a result puts it in the inbox. Most jobs never get there, so the inbox starts from
# the marked or restored ones, through the jobs_seen index, instead of reading every result.
SURFACED = "(j.surfaced_at IS NOT NULL OR j.restore_override IS NOT NULL)"
# The jobs_seen index's own condition. A query names it so PostgreSQL can use that index.
SEEN = f"({SURFACED} OR {DECIDED})"
AUTOMATED = "j.restore_override IS NULL"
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
# The outcomes that put a job in the inbox.
INBOX_OUTCOMES = ("strong", "plausible", "needs_review")
INBOX_ASSESSMENT = f"(a.state='complete' AND a.result->>'outcome' IN {INBOX_OUTCOMES})"
# A cancelled recheck or a manual restore keeps the previous result. An active recheck keeps a location-confirmed
# result visible until the new result arrives.
SHOWN_RESULT = f"""(a.version=j.current_version OR current_assessment.state NOT IN ('queued','running')
    OR COALESCE({LOCATION_SCOPE}='eligible', NOT EXISTS (
        SELECT FROM jsonb_array_elements(a.result->'unknowns') u
        WHERE u->>'criterion' IN {LOCATION_CRITERIA})))"""
TO_REVIEW = f"""{UNACTED} AND {SURFACED} AND (({INBOX_ASSESSMENT} AND {SHOWN_RESULT}
    AND {POSTING_UNVERIFIED} IS NOT TRUE AND {WORKDAY_REPLACEMENT_PENDING} IS NOT TRUE)
    OR j.restore_override IS NOT NULL)"""
EXCLUDED = f"({LOCATION_SCOPE}='excluded' OR (a.state='complete' AND a.result->>'outcome'='excluded'))"
SCREENED_OUT = f"{OPEN} AND {NOT_BLOCKED} AND {AUTOMATED} AND {EXCLUDED}"
# How many jobs SCREENED_OUT holds. Most of an account's jobs are, so the count reads them and their results from two
# indexes made for it (jobs_undecided, assessments_excluding) instead of the tables. The first condition is the second
# index's own: a complete result in it excludes the job, and one still being checked needs its displayed result.
SCREENED_OUT_COUNT = f"""SELECT count(*) FROM jobs j
    JOIN assessments current_assessment ON current_assessment.version=j.current_version
        AND current_assessment.workspace_id=j.workspace_id
        AND (current_assessment.state<>'complete' OR current_assessment.result->>'outcome'='excluded'
             OR current_assessment.result->>'location_scope'='excluded')
    WHERE {OPEN} AND {NOT_BLOCKED} AND {AUTOMATED} AND (current_assessment.state='complete' OR EXISTS (
        SELECT FROM assessments a
        WHERE a.version={DISPLAYED_VERSION} AND a.workspace_id=j.workspace_id AND {EXCLUDED}))"""
VISIBLE = f"({DECIDED} OR ({TO_REVIEW}))"
# Recommended order fuses two orders by rank: a job at place p of one adds 1/(RECOMMENDED_K + p). 60 is the usual constant.
RECOMMENDED_K = 60


# Grouping uses the assessed place names and work mode. Cards can also show the original board label.
ASSESSED_LOCATION_JOIN = """
    CROSS JOIN LATERAL (SELECT a.result->'work_location' AS finding) saved
    CROSS JOIN LATERAL (SELECT ARRAY(SELECT jsonb_array_elements_text(saved.finding->'places')) AS names,
        (SELECT mode FROM (SELECT CASE WHEN saved.finding IS NOT NULL THEN saved.finding->>'arrangement'
                                       ELSE j.posting->>'workplace' END AS mode) stated
         WHERE mode IN ('remote', 'hybrid', 'onsite')) AS mode) geo
"""


# A repost that only changes the posting date its text states is the same ad. Row-level security keeps a
# COALESCE from using the index (jobs_ad_text).
AD_TEXT = "CASE WHEN j.undated_digest IS NULL THEN j.description_digest ELSE j.undated_digest END"


# One job an employer lists several times, once per country say, is one card in review: the same employer, role and text.
# The role stays part of it, since one text can stand under a Senior and a Staff title. A remote job's copies differ only
# in the place they are listed under. Any other job is a separate one in each place. The card shows a copy that hires
# where the person lives, if one does. A decision keeps its own job, and takes the other copies out of review,
# except that skipping a copy that does not hire there leaves one that does.
# An ad no other job shares needs no group, so only the jobs of a shared one read their results and openings here.
def review_ads(*, same_text=False):
    candidates = f"AND {AD_TEXT}=%(text)s" if same_text else f"""AND j.id IN (
            SELECT id FROM (SELECT j.id, count(*) OVER (PARTITION BY j.employer_key, {AD_TEXT}) AS copies
                            FROM jobs j WHERE {SEEN}) ads WHERE copies>1)"""
    return f"""
    SELECT *, CASE WHEN eligible THEN bool_and(undecided OR skipped AND NOT eligible) OVER (PARTITION BY group_key)
                   ELSE bool_and(undecided) OVER (PARTITION BY group_key) END AS in_review
    FROM (
        SELECT j.id, j.url, {AWAITING_DECISION} AS undecided, {SKIPPED} AS skipped,
               ({LOCATION_SCOPE}='eligible') IS TRUE AS eligible,
               CASE WHEN j.restore_override IS NULL
                    THEN jsonb_build_array(j.employer_key, listed.role_key, encode({AD_TEXT},'hex'), geo.mode,
                        CASE WHEN geo.mode IS DISTINCT FROM 'remote' THEN jsonb_build_array(j.posting->>'location',
                            ARRAY(SELECT DISTINCT lower(name) FROM unnest(geo.names) AS name ORDER BY lower(name))) END)::text
                    ELSE j.id END AS group_key
        {JOBS} JOIN rolewatch_index.openings listed ON listed.id=j.opening_id {ASSESSED_LOCATION_JOIN}
        WHERE j.employer_key<>'' AND listed.role_key<>'' AND j.description_digest<>sha256('') AND {SEEN} {candidates}
          AND (({TO_REVIEW}) OR ({DECIDED}))
    ) variants
"""
# Keep individual screened-out jobs in the combined queue totals.
REVIEW_JOBS = f"{JOBS} LEFT JOIN ({review_ads()}) review_ad ON review_ad.id=j.id"
REVIEW_GROUP_KEY = "COALESCE(review_ad.group_key,j.id)"
INBOX_FILTER = f"{TO_REVIEW} AND review_ad.in_review IS DISTINCT FROM false"
