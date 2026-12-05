CREATE INDEX assessments_matching_runs ON assessments (run_id)
WHERE state = 'complete' AND result->>'outcome' IN ('strong', 'plausible');
