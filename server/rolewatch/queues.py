"""Shared predicates for jobs and assessment queues."""

COMPANY_NAME_KEY_SQL = r"lower(btrim(regexp_replace({}, '\s+', ' ', 'g')))"
CANONICAL_JOB = "j.duplicate_of IS NULL"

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
ON_BOARD = """(EXISTS (SELECT FROM job_sources s WHERE (s.workspace_id,s.job_id) = (j.workspace_id,j.id) AND s.on_board)
    OR EXISTS (
        WITH RECURSIVE lineage(id,state,merged_into) AS (
            SELECT o.id,o.state,o.merged_into
            FROM index_job_openings x JOIN rolewatch_index.openings o ON o.id=x.opening_id
            WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id)
            UNION ALL
            SELECT o.id,o.state,o.merged_into
            FROM lineage l JOIN rolewatch_index.openings o ON o.id=l.merged_into
            WHERE l.state='merged'
        )
        SELECT FROM lineage WHERE state='open'
    ))"""
# An application's posting is gone: nothing shows it open, and the index or a source check says it left.
POSTING_CLOSED = f"""NOT {ON_BOARD}
    AND ({INDEX_TRACKED} OR (EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.last_check_present IS FALSE)
         AND NOT EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.last_check_present IS TRUE)))"""
# A board whose last full read, ours or the daily dataset's, is two days old: most of its jobs there are gone by then.
# A board never read in full is not stale: its reads never finished, and its jobs are mostly live.
STALE_BOARD = "GREATEST(s.last_complete_read,s.feed_read_at) < now()-interval '48 hours'"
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
NOT_BLOCKED = f"""NOT EXISTS (
    SELECT FROM employer_exclusions e WHERE e.name={COMPANY_NAME_KEY_SQL.format('j.company')}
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
TO_REVIEW = f"{UNACTED} AND ({INBOX_ASSESSMENT} OR j.restore_override IS NOT NULL)"
SCREENED_OUT = f"""{OPEN} AND {NOT_BLOCKED} AND {AUTOMATED} AND ({LOCATION_SCOPE}='excluded'
                   OR (a.state='complete' AND a.result->>'outcome'='excluded'))"""
VISIBLE = f"({DECIDED} OR ({TO_REVIEW}))"
