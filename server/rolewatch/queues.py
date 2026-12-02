"""Job and assessment predicates shared by inbox browsing and baseline sampling."""
from psycopg import sql

from .store import APPLIED_STATUSES, COMPANY_NAME_KEY_SQL

OPEN = """j.status='Not applied yet' AND EXISTS
          (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)"""
AUTOMATED = """j.restore_override IS NULL AND COALESCE(a.result->>'reviewed_by_user', 'false') <> 'true'
               AND COALESCE(a.review->>'decision', '') <> 'decline'"""
_SAVED_LOCATION_SCOPE = "COALESCE(a.result->>'location_scope', j.posting->>'location_scope')"
LOCATION_SCOPE = f"CASE {_SAVED_LOCATION_SCOPE} WHEN 'brazil' THEN 'eligible' ELSE {_SAVED_LOCATION_SCOPE} END"
MATCH = "a.state='complete' AND a.result->>'outcome' IN ('strong','plausible')"
DEMO_JOB = "COALESCE((j.posting->'raw'->>'demo')::boolean,false)"
NOT_BLOCKED = f"""({DEMO_JOB} OR NOT EXISTS (
    SELECT FROM employer_exclusions e WHERE e.name={COMPANY_NAME_KEY_SQL.format('j.company')}
))"""
UNACTED = f"""j.status='Not applied yet'
             AND {NOT_BLOCKED}
             AND (({OPEN}) OR j.restore_override->>'restored_from'='skipped')
             AND ({LOCATION_SCOPE} IS DISTINCT FROM 'excluded' OR j.restore_override IS NOT NULL)"""
NEEDS_REVIEW = f"{UNACTED} AND a.state='review'"
TO_REVIEW = f"""{UNACTED} AND (a.state='review' OR j.restore_override IS NOT NULL
    OR (a.state='complete' AND a.result->>'outcome' IN ('strong','plausible','needs_review','deferred')))"""
SCREENED_OUT = f"""{OPEN} AND {NOT_BLOCKED} AND {AUTOMATED} AND ({LOCATION_SCOPE}='excluded'
                   OR (a.state='complete' AND a.result->>'outcome'='excluded'))"""
VISIBLE = f"(j.status <> 'Not applied yet' OR ({TO_REVIEW}))"

# A rejection is an employer outcome on an application. Only an explicit candidate skip is negative.
APPLIED_STATUS_SQL = sql.SQL(", ").join(map(sql.Literal, APPLIED_STATUSES)).as_string()
DECISION_CASE = f"""CASE WHEN j.status IN ({APPLIED_STATUS_SQL}) THEN 'consider'
                        WHEN j.status='Decided not to apply' THEN 'skip' END"""
REAL_JOB = f"j.duplicate_of IS NULL AND NOT {DEMO_JOB}"
