ALTER TABLE jobs
    ADD COLUMN posting_location_scope text GENERATED ALWAYS AS (posting->>'location_scope') STORED,
    ADD COLUMN posting_published text GENERATED ALWAYS AS (
        COALESCE(posting#>>ARRAY['raw', 'publishedAt'], posting#>>ARRAY['raw', 'first_published'])
    ) STORED;
