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

        -- Distinct old versions can differ only in derived display fields. Keep all their historical rows and
        -- give the shared content key to the current version, or to the last observed copy if none is current.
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
        CREATE INDEX posting_versions_read_board ON rolewatch_index.posting_versions (version,board_facts_revision)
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
            SELECT embedding_key FROM index_version_map WHERE old_version=e.version LIMIT 1
        ) m ON true
        WHERE m.embedding_key IS NOT NULL
        ON CONFLICT DO NOTHING;
        GRANT SELECT ON rolewatch_index.embeddings TO rolewatch_workspace;
        DROP TABLE rolewatch_index.version_embeddings;
        SET LOCAL statement_timeout = '60s';
    """)
