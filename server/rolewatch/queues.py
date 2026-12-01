"""Job and assessment predicates shared by inbox browsing and baseline sampling."""

OPEN = """j.status='Not applied yet' AND EXISTS
          (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)"""
AUTOMATED = """j.restore_override IS NULL AND COALESCE(a.result->>'reviewed_by_user', 'false') <> 'true'
               AND COALESCE(a.review->>'decision', '') <> 'decline'"""
LOCATION_SCOPE = "COALESCE(a.result->>'location_scope', j.posting->>'location_scope')"
MATCH = "a.state='complete' AND a.result->>'outcome' IN ('strong','plausible')"
UNACTED = f"""j.status='Not applied yet'
             AND (({OPEN}) OR j.restore_override->>'restored_from'='skipped')
             AND ({LOCATION_SCOPE} IS DISTINCT FROM 'excluded' OR j.restore_override IS NOT NULL)"""
NEEDS_REVIEW = f"{UNACTED} AND a.state='review'"
TO_REVIEW = f"{UNACTED} AND ({MATCH} OR a.state='review' OR j.restore_override IS NOT NULL)"
SCREENED_OUT = f"""{OPEN} AND {AUTOMATED} AND ({LOCATION_SCOPE}='excluded'
                   OR (a.state='complete' AND a.result->>'outcome' IN ('excluded','deferred')))"""
VISIBLE = f"(j.status <> 'Not applied yet' OR ({TO_REVIEW}))"

# A rejection is an employer outcome on an application. Only an explicit candidate skip is negative.
DECISION_CASE = """CASE WHEN j.status IN ('Submitted','Interviewing','Offer','Rejected') THEN 'consider'
                        WHEN j.status='Decided not to apply' THEN 'skip' END"""
REAL_JOB = "j.duplicate_of IS NULL AND NOT COALESCE((j.posting->'raw'->>'demo')::boolean,false)"
