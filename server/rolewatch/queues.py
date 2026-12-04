"""Shared predicates for jobs and assessment queues."""

COMPANY_NAME_KEY_SQL = r"lower(btrim(regexp_replace({}, '\s+', ' ', 'g')))"
CANONICAL_JOB = "j.duplicate_of IS NULL"
OPEN = """j.status='Not applied yet' AND EXISTS
          (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)"""
AUTOMATED = """j.restore_override IS NULL AND COALESCE(a.result->>'reviewed_by_user', 'false') <> 'true'
               AND COALESCE(a.review->>'decision', '') <> 'decline'"""
LOCATION_SCOPE = "COALESCE(a.result->>'location_scope', j.posting->>'location_scope')"
MATCH = "a.state='complete' AND a.result->>'outcome' IN ('strong','plausible')"
NOT_BLOCKED = f"""NOT EXISTS (
    SELECT FROM employer_exclusions e WHERE e.name={COMPANY_NAME_KEY_SQL.format('j.company')}
)"""
UNACTED = f"""j.status='Not applied yet'
             AND {NOT_BLOCKED}
             AND (({OPEN}) OR j.restore_override->>'restored_from'='skipped')
             AND ({LOCATION_SCOPE} IS DISTINCT FROM 'excluded' OR j.restore_override IS NOT NULL)"""
REVIEW_RESULT = """(a.state='review' OR (a.version<>j.current_version AND a.result->>'review_question' IS NOT NULL))"""
INBOX_ASSESSMENT = f"""({REVIEW_RESULT}
    OR (a.state='complete' AND a.result->>'outcome' IN ('strong','plausible','needs_review')))"""
NEEDS_REVIEW = f"{UNACTED} AND {REVIEW_RESULT}"
TO_REVIEW = f"""{UNACTED} AND ({INBOX_ASSESSMENT} OR j.restore_override IS NOT NULL
    OR (current_assessment.state IN ('queued','running') AND current_assessment.review->>'decision'='accept'))"""
SCREENED_OUT = f"""{OPEN} AND {NOT_BLOCKED} AND {AUTOMATED} AND ({LOCATION_SCOPE}='excluded'
                   OR (a.state='complete' AND a.result->>'outcome'='excluded'))"""
VISIBLE = f"(j.status <> 'Not applied yet' OR ({TO_REVIEW}))"
