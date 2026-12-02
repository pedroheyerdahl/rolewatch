CREATE TABLE screening_usage (
    day date PRIMARY KEY,
    used integer NOT NULL
);

ALTER TABLE sources ADD COLUMN title_triage jsonb;
