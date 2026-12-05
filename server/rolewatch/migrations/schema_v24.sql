UPDATE runs
SET kind='rescreen', sources=(
    SELECT COALESCE(jsonb_agg(receipt ORDER BY position), '[]'::jsonb)
    FROM jsonb_array_elements(sources) WITH ORDINALITY AS source(receipt, position)
    WHERE receipt->>'id' IS DISTINCT FROM 'criteria'
)
WHERE kind='live' AND sources @> '[{"id":"criteria"}]';

DROP INDEX runs_recent;
CREATE INDEX runs_recent ON runs (created_at DESC, id DESC)
WHERE kind IN ('search','live','rescreen');

CREATE TABLE inbox_revision (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    revision bigint NOT NULL DEFAULT 0
);
INSERT INTO inbox_revision DEFAULT VALUES;
