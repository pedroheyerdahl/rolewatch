ALTER TABLE assessments ALTER COLUMN input DROP NOT NULL;
ALTER TABLE assessments ADD CONSTRAINT assessments_input_required
    CHECK (input IS NOT NULL OR (state IN ('cancelled','superseded') AND review IS NULL)) NOT VALID;

CREATE INDEX assessments_retirable_input ON assessments (version)
    WHERE input IS NOT NULL AND state IN ('cancelled','superseded') AND review IS NULL;
