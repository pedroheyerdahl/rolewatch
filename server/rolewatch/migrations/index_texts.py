"""Store each posting description once, compressed, instead of inside every version's payload (index_text)."""
from itertools import batched

from .. import index_text
from ..index_text import MAX_DESCRIPTION_CHARS

# Converting in place writes every version again beside the old rows, about half the table in new files. Production
# holds too many versions for its free disk, so it reloads the table through the backup bucket instead (OPERATIONS.md,
# 69 → 70) and runs this on the emptied table.
IN_PLACE_ROWS = 500_000


def migrate(conn, _version):
    # Counted before any lock beyond reading, so a refused release leaves the running one serving.
    rows = conn.execute(f"""SELECT count(*) AS n FROM (SELECT FROM rolewatch_index.posting_versions
                            LIMIT {IN_PLACE_ROWS + 1}) v""").fetchone()["n"]
    if rows > IN_PLACE_ROWS:
        raise RuntimeError(f"posting_versions holds over {IN_PLACE_ROWS} rows: reload it as OPERATIONS.md "
                           "describes for 69 → 70.")
    conn.execute("""
        SET LOCAL statement_timeout = '30min';
        CREATE TABLE rolewatch_index.text_dictionaries (
            id bigint PRIMARY KEY,  -- the zstd dictionary ID each frame compressed with it names
            body bytea NOT NULL,
            trained_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE rolewatch_index.texts (
            digest bytea PRIMARY KEY,  -- SHA-256 of the text
            body bytea NOT NULL        -- a zstd frame, compressed already
        );
        ALTER TABLE rolewatch_index.texts ALTER COLUMN body SET STORAGE EXTERNAL;
        -- Workspace matching reads the index's postings, now with their texts.
        GRANT SELECT ON rolewatch_index.texts, rolewatch_index.text_dictionaries TO rolewatch_workspace;
        ALTER TABLE rolewatch_index.posting_versions
            ADD COLUMN description_digest bytea REFERENCES rolewatch_index.texts;
    """)
    if rows:
        _convert(conn)
    conn.execute("""
        CREATE INDEX posting_versions_description_digest ON rolewatch_index.posting_versions (description_digest);
        SET LOCAL statement_timeout = '60s';
    """)


def save_texts(conn, rows):
    """Store each row's description (`title`, `description`) and return its digest and, for a description longer than
    screening reads, the read key of the cut text the index keeps, as the index cuts new ones. The production reload
    (OPERATIONS.md, 69 → 70) stores its rows through this too."""
    from .. import description_facts  # It imports the store, which imports this module.
    texts = [row["description"][:MAX_DESCRIPTION_CHARS] for row in rows]
    return [(digest, description_facts.read_key({"title": row["title"], "description": text})
             if len(text) < len(row["description"]) else None)
            for row, text, digest in zip(rows, texts, index_text.save(conn, texts), strict=True)]


def _convert(conn):
    index_text.train(conn, [row["text"] for row in conn.execute(f"""
        SELECT left(posting->>'description',{MAX_DESCRIPTION_CHARS}) AS text
        FROM rolewatch_index.posting_versions WHERE jsonb_typeof(posting->'description')='string'
        ORDER BY random() LIMIT {index_text.TRAINING_SAMPLES}""")])
    conn.execute("""CREATE TEMP TABLE version_texts (opening_id bigint, version text, digest bytea, read_digest text)
                    ON COMMIT DROP""")
    with conn.cursor("version_texts") as rows:
        rows.execute("""SELECT opening_id,version,posting->>'title' AS title,posting->>'description' AS description
                        FROM rolewatch_index.posting_versions WHERE jsonb_typeof(posting->'description')='string'""")
        for page in batched(rows, 1000):
            saved = save_texts(conn, page)
            with conn.cursor().copy("COPY version_texts FROM STDIN") as copy:
                for row, (digest, read_digest) in zip(page, saved, strict=True):
                    copy.write_row((row["opening_id"], row["version"], digest, read_digest))
    conn.execute("""
        UPDATE rolewatch_index.posting_versions v
        SET posting=v.posting-'description',description_digest=t.digest,read_digest=COALESCE(t.read_digest,v.read_digest)
        FROM version_texts t WHERE (v.opening_id,v.version)=(t.opening_id,t.version);
        UPDATE rolewatch_index.posting_versions SET posting=posting-'description' WHERE posting ? 'description';
    """)
