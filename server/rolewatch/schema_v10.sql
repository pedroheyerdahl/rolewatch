ALTER TABLE screening_usage ADD COLUMN preferred_attempts integer NOT NULL DEFAULT 0;
ALTER TABLE runs ADD COLUMN greenhouse_pay_reads integer NOT NULL DEFAULT 0;
