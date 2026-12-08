"""Record each source posting's opening and most recently observed version."""


def migrate(conn, _version):
    conn.execute("""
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
    """)
