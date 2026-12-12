"""Rekey the index without copying posting payloads or trusting old board reads."""
from itertools import batched

from .. import index_version


def migrate(conn, _version):
    conn.execute("""
        SET LOCAL statement_timeout = '30min';
        ALTER TABLE rolewatch_index.posting_versions
            ADD COLUMN board_facts jsonb,
            ADD COLUMN board_facts_revision text,
            ADD COLUMN embedding_key text;
        CREATE TABLE rolewatch_index.board_facts_reader (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            revision text NOT NULL
        );
        CREATE TEMP TABLE index_version_map (
            opening_id bigint NOT NULL,
            old_version text NOT NULL,
            new_version text NOT NULL,
            embedding_key text NOT NULL,
            PRIMARY KEY (opening_id, old_version)
        ) ON COMMIT DROP;
    """)
    # The old payload identifies the history row. Only a fresh listing can make its facts readable.
    with conn.cursor("old_index_versions") as rows:
        rows.execute("""
            SELECT v.opening_id,v.version,v.posting,s.kind FROM rolewatch_index.posting_versions v
            JOIN rolewatch_index.sources s ON s.id=v.source_id
        """)
        for page in batched(rows, 1000):
            with conn.cursor().copy("COPY index_version_map FROM STDIN") as copy:
                for row in page:
                    version = index_version.posting_version(row["kind"], row["posting"])
                    copy.write_row((row["opening_id"], row["version"], version, index_version.embedding_key(row["posting"])))

    conn.execute("""
        CREATE INDEX ON index_version_map (old_version);
        ANALYZE index_version_map;
    """)
    conn.execute("""
        -- Keep a duplicate when any current, presence, or pending batch reference still points to it.
        CREATE TEMP TABLE duplicate_versions ON COMMIT DROP AS
        WITH ranked AS (
            SELECT m.opening_id,m.old_version,row_number() OVER (
                PARTITION BY m.opening_id,m.new_version
                ORDER BY (o.current_version=m.old_version) DESC,v.seen_at DESC,m.old_version
            ) AS position
            FROM index_version_map m JOIN rolewatch_index.posting_versions v
                ON (v.opening_id,v.version)=(m.opening_id,m.old_version)
            JOIN rolewatch_index.openings o ON o.id=m.opening_id
        )
        SELECT r.opening_id,r.old_version FROM ranked r
        WHERE r.position>1
          AND NOT EXISTS (SELECT FROM rolewatch_index.posting_presence p
                          WHERE (p.opening_id,p.version)=(r.opening_id,r.old_version))
          AND NOT EXISTS (SELECT FROM rolewatch_index.openings o WHERE o.current_version=r.old_version)
          AND NOT EXISTS (SELECT FROM rolewatch_index.description_batches b, jsonb_each(b.items) item
                          WHERE item.value->>1=r.old_version);

        -- A deleted version may own the only saved vector for the kept row's text.
        CREATE TEMP TABLE duplicate_embedding_keys ON COMMIT DROP AS
        SELECT DISTINCT m.old_version,m.embedding_key
        FROM duplicate_versions d JOIN index_version_map m USING (opening_id,old_version)
        JOIN rolewatch_index.embeddings e ON e.version=d.old_version;
        CREATE INDEX ON duplicate_embedding_keys (old_version);
    """)
    deleted = conn.execute("""
        WITH deleted AS (
            DELETE FROM rolewatch_index.posting_versions v USING duplicate_versions d
            WHERE (v.opening_id,v.version)=(d.opening_id,d.old_version)
            RETURNING pg_column_size(v.posting) AS bytes
        )
        SELECT count(*) AS rows,COALESCE(sum(bytes),0) AS bytes FROM deleted
    """).fetchone()
    conn.execute("""
        DELETE FROM index_version_map m USING duplicate_versions d
        WHERE (m.opening_id,m.old_version)=(d.opening_id,d.old_version);

        -- Referenced copies retain their keys. The canonical key goes to the current or last observed version.
        WITH ranked AS (
            SELECT m.opening_id,m.old_version,row_number() OVER (
                PARTITION BY m.opening_id,m.new_version
                ORDER BY (o.current_version=m.old_version) DESC,v.seen_at DESC,m.old_version
            ) AS position
            FROM index_version_map m JOIN rolewatch_index.posting_versions v
                ON (v.opening_id,v.version)=(m.opening_id,m.old_version)
            JOIN rolewatch_index.openings o ON o.id=m.opening_id
        )
        UPDATE index_version_map m SET new_version=m.old_version FROM ranked r
        WHERE (m.opening_id,m.old_version)=(r.opening_id,r.old_version) AND r.position>1;

        UPDATE rolewatch_index.posting_versions v SET version=m.new_version,embedding_key=m.embedding_key
        FROM index_version_map m WHERE (v.opening_id,v.version)=(m.opening_id,m.old_version);
        UPDATE rolewatch_index.posting_presence p SET version=m.new_version
        FROM index_version_map m WHERE (p.opening_id,p.version)=(m.opening_id,m.old_version);
        UPDATE rolewatch_index.openings o SET current_version=m.new_version
        FROM index_version_map m WHERE (o.id,o.current_version)=(m.opening_id,m.old_version);

        -- A merged opening can still name a version moved to a survivor. The same old digest always has the same text.
        WITH moved AS (
            SELECT DISTINCT ON (old_version) old_version,new_version FROM index_version_map ORDER BY old_version,opening_id
        )
        UPDATE rolewatch_index.openings o SET current_version=m.new_version
        FROM moved m WHERE o.state='merged' AND o.current_version=m.old_version;

        -- A provider batch already in flight still needs the posting text it was submitted with.
        UPDATE rolewatch_index.description_batches b SET items=COALESCE((
            SELECT jsonb_object_agg(item.key,CASE WHEN m.new_version IS NULL THEN item.value ELSE
                jsonb_set(jsonb_set(item.value,'{0}',to_jsonb(m.opening_id)),'{1}',to_jsonb(m.new_version)) END)
            FROM jsonb_each(b.items) item LEFT JOIN LATERAL (
                SELECT opening_id,new_version FROM index_version_map WHERE old_version=item.value->>1
                ORDER BY (opening_id=(item.value->>0)::bigint) DESC, opening_id LIMIT 1
            ) m ON true
        ),'{}'::jsonb);

        ALTER TABLE rolewatch_index.posting_versions ALTER COLUMN embedding_key SET NOT NULL;
        CREATE INDEX posting_versions_read_board ON rolewatch_index.posting_versions (board_facts_revision,version)
            WHERE board_facts_revision IS NOT NULL;
        GRANT SELECT (version,board_facts,board_facts_revision) ON rolewatch_index.posting_versions TO rolewatch_workspace;

        ALTER TABLE rolewatch_index.embeddings RENAME TO version_embeddings;
        CREATE TABLE rolewatch_index.embeddings (
            text_digest text NOT NULL,
            model text NOT NULL,
            embedding halfvec NOT NULL,
            PRIMARY KEY (text_digest,model)
        );
        INSERT INTO rolewatch_index.embeddings (text_digest,model,embedding)
        SELECT m.embedding_key,e.model,e.embedding
        FROM rolewatch_index.version_embeddings e LEFT JOIN LATERAL (
            SELECT embedding_key FROM (
                SELECT embedding_key FROM index_version_map WHERE old_version=e.version
                UNION ALL
                SELECT embedding_key FROM duplicate_embedding_keys WHERE old_version=e.version
            ) keys LIMIT 1
        ) m ON true
        WHERE m.embedding_key IS NOT NULL
        ON CONFLICT DO NOTHING;
        GRANT SELECT ON rolewatch_index.embeddings TO rolewatch_workspace;
        DROP TABLE rolewatch_index.version_embeddings;
        SET LOCAL statement_timeout = '60s';
    """)
    print(f"Deleted {deleted['rows']:,} unreferenced duplicate index versions ({deleted['bytes']:,} posting bytes).")


def split(conn, _version):
    conn.execute("""
        SET LOCAL statement_timeout = '15min';
        -- A reader change rewrites every version's board facts. Kept apart, that rewrite touches this small table
        -- instead of the posting rows, whose payloads would otherwise be copied each time. The old columns and their
        -- index stay until no running release reads them; the release before this one still does.
        -- Holding off writers while the facts are copied keeps every copied row pointing at a version that exists.
        LOCK TABLE rolewatch_index.posting_versions IN SHARE ROW EXCLUSIVE MODE;
        CREATE TABLE rolewatch_index.version_board_facts (
            version text NOT NULL,
            opening_id bigint NOT NULL,
            revision text NOT NULL,
            facts jsonb NOT NULL
        );
        INSERT INTO rolewatch_index.version_board_facts (version,opening_id,revision,facts)
        SELECT version,opening_id,board_facts_revision,board_facts FROM rolewatch_index.posting_versions
        WHERE board_facts_revision IS NOT NULL AND board_facts IS NOT NULL;
        -- Version first: a merge moves a version to another opening, and the screening that queued it finds it by
        -- version alone.
        ALTER TABLE rolewatch_index.version_board_facts ADD PRIMARY KEY (version,opening_id),
            ADD FOREIGN KEY (opening_id,version) REFERENCES rolewatch_index.posting_versions (opening_id,version)
                ON UPDATE CASCADE ON DELETE CASCADE;
        CREATE INDEX version_board_facts_revision ON rolewatch_index.version_board_facts (revision);
        GRANT SELECT ON rolewatch_index.version_board_facts TO rolewatch_workspace;
        ANALYZE rolewatch_index.version_board_facts;
    """)
