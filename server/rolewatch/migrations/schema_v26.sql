ALTER TABLE runs
    ADD COLUMN recheck_usage_day date,
    ADD COLUMN recheck_calls integer NOT NULL DEFAULT 0;
