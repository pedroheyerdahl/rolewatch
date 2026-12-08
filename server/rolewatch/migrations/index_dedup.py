"""Record reversible merges of index openings that are the same opening under different identity keys."""
from ..queues import COMPANY_NAME_KEY_SQL


def migrate(conn, _version):
    conn.execute(f"""
        ALTER TABLE rolewatch_index.openings DROP CONSTRAINT openings_state_check,
            ADD CONSTRAINT openings_state_check CHECK (state IN ('open','closed','merged')),
            ADD COLUMN merged_into bigint REFERENCES rolewatch_index.openings(id),
            ADD COLUMN dedup_checked_at timestamptz;
        -- Openings indexed before this release are not compared again.
        UPDATE rolewatch_index.openings SET dedup_checked_at=now();
        CREATE INDEX openings_dedup_pending ON rolewatch_index.openings (id)
            WHERE dedup_checked_at IS NULL AND state<>'merged';
        CREATE INDEX openings_employer_key ON rolewatch_index.openings (({COMPANY_NAME_KEY_SQL.format('employer')}))
            WHERE state<>'merged';
        CREATE INDEX openings_merged_into ON rolewatch_index.openings (merged_into) WHERE merged_into IS NOT NULL;

        CREATE TABLE rolewatch_index.opening_merges (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            opening_id bigint NOT NULL REFERENCES rolewatch_index.openings(id),
            into_id bigint NOT NULL REFERENCES rolewatch_index.openings(id),
            method text NOT NULL CHECK (method IN ('identity_key','similarity','model')),
            evidence jsonb NOT NULL,
            keys_added text[] NOT NULL,
            posting_keys text[] NOT NULL,
            merged_at timestamptz NOT NULL DEFAULT now(),
            reversed_at timestamptz
        );
        CREATE UNIQUE INDEX opening_merges_active ON rolewatch_index.opening_merges (opening_id)
            WHERE reversed_at IS NULL;
    """)
