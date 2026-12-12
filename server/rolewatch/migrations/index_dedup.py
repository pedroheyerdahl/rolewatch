"""Record reversible merges of index openings that are the same opening under different identity keys.

A merge moves single postings between openings, so each source posting records its own opening and presence, and that
record replaces the per-opening source links."""
# The employer key this release used, kept literal so the migration stays as it ran.
COMPANY_NAME_KEY_SQL = r"lower(btrim(regexp_replace({}, '\s+', ' ', 'g')))"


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
        CREATE TABLE rolewatch_index.posting_presence (
            source_id bigint NOT NULL REFERENCES rolewatch_index.sources(id),
            posting_key text NOT NULL,
            opening_id bigint NOT NULL REFERENCES rolewatch_index.openings(id),
            version text NOT NULL,
            last_seen timestamptz NOT NULL DEFAULT now(),
            present boolean NOT NULL DEFAULT true,
            PRIMARY KEY (source_id, posting_key)
        );
        CREATE INDEX posting_presence_opening ON rolewatch_index.posting_presence (opening_id,source_id);
        INSERT INTO rolewatch_index.posting_presence (source_id,posting_key,opening_id,version,last_seen,present)
        SELECT DISTINCT ON (v.source_id, v.posting->>'key')
               v.source_id, v.posting->>'key', v.opening_id, v.version, os.last_seen, os.present
        FROM rolewatch_index.posting_versions v
        JOIN rolewatch_index.openings o ON o.id=v.opening_id
        JOIN rolewatch_index.opening_sources os ON (os.opening_id,os.source_id)=(v.opening_id,v.source_id)
        ORDER BY v.source_id, v.posting->>'key', os.present DESC,(v.version=o.current_version) DESC,
                 os.last_seen DESC,v.seen_at DESC,v.version;
        DROP TABLE rolewatch_index.opening_sources;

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
