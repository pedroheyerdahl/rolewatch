ALTER TABLE rolewatch_control.provider_usage
    ADD COLUMN IF NOT EXISTS reserved_dollars numeric NOT NULL DEFAULT 0 CHECK (reserved_dollars >= 0),
    ADD COLUMN IF NOT EXISTS unreported_dollars numeric NOT NULL DEFAULT 0 CHECK (unreported_dollars >= 0);

-- Historical rows have daily token totals without model, cache, or per-request detail.
-- Use standard Terra cache-write and output rates, with the long-context rates
-- when the daily input could have included a request above 272,000 tokens.
UPDATE rolewatch_control.provider_usage
SET openai_estimated_dollars = (
    input_tokens * CASE WHEN input_tokens > 272000 THEN 2.50 ELSE 1.25 END
    + output_tokens * CASE WHEN input_tokens > 272000 THEN 7.50 ELSE 5.00 END
) / 1000000
WHERE provider = 'openai'
    AND openai_estimated_dollars IS NULL
    AND (input_tokens > 0 OR output_tokens > 0);
