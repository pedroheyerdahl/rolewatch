"""Key employers by one registry key, sign openings for dedup, and record every dedup decision.

Openings start unsigned, so the next dedup step signs the whole index in batches before comparing. Blocked companies
and workspace jobs take the registry key, so every spelling of a blocked employer is blocked."""
from psycopg.types.json import Jsonb

from ..employers import employer_key


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_index.employers (
            key text PRIMARY KEY,
            name text NOT NULL,
            quality smallint NOT NULL
        );
        GRANT SELECT ON rolewatch_index.employers TO rolewatch_workspace;

        ALTER TABLE rolewatch_index.openings DROP COLUMN employer,
            ADD COLUMN employer_key text,
            ADD COLUMN role_key text,
            ADD COLUMN signed_version text,
            ADD COLUMN city_keys text[] NOT NULL DEFAULT '{}',
            ADD COLUMN country_keys text[] NOT NULL DEFAULT '{}';
        CREATE INDEX openings_role ON rolewatch_index.openings (employer_key, role_key, id) WHERE state<>'merged';
        CREATE INDEX openings_role_places ON rolewatch_index.openings (employer_key, role_key, city_keys, country_keys, id)
            WHERE state<>'merged';
        CREATE INDEX openings_unsigned ON rolewatch_index.openings (id)
            WHERE signed_version IS DISTINCT FROM current_version AND state<>'merged';

        CREATE TABLE rolewatch_index.dedup_decisions (
            opening_id bigint NOT NULL REFERENCES rolewatch_index.openings(id),
            other_id bigint NOT NULL REFERENCES rolewatch_index.openings(id),
            verdict text NOT NULL CHECK (verdict IN ('same','different','unclear')),
            method text NOT NULL,
            evidence jsonb NOT NULL,
            decided_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (opening_id, other_id)
        );

        ALTER TABLE jobs ADD COLUMN employer_key text;
        ALTER TABLE employer_exclusions RENAME COLUMN name TO key;
        ALTER TABLE employer_exclusions ADD COLUMN label text;
    """)
    jobs = conn.execute("SELECT workspace_id,id,company FROM jobs").fetchall()
    conn.execute("""UPDATE jobs j SET employer_key=r.key
                    FROM jsonb_to_recordset(%s) AS r(workspace_id uuid,id text,key text)
                    WHERE (j.workspace_id,j.id)=(r.workspace_id,r.id)""",
                 (Jsonb([{"workspace_id": str(row["workspace_id"]), "id": row["id"],
                          "key": employer_key(row["company"])} for row in jobs]),))
    # Each blocked name was saved lowercased. It becomes the label shown in Settings. A `domain:` rule matched a
    # posting's host, which blocks no longer do, so it is dropped rather than kept as a rule that matches nothing.
    blocked = conn.execute("SELECT workspace_id,key AS name FROM employer_exclusions WHERE key NOT LIKE 'domain:%'").fetchall()
    conn.execute("DELETE FROM employer_exclusions")
    for row in blocked:
        conn.execute("""INSERT INTO employer_exclusions(workspace_id,key,label) VALUES (%s,%s,%s)
                        ON CONFLICT DO NOTHING""", (row["workspace_id"], employer_key(row["name"]), row["name"]))
    conn.execute("ALTER TABLE employer_exclusions ALTER COLUMN label SET NOT NULL")
    # Source discovery's backoff is kept per employer, so each employer keeps its attempts and wait under the new key.
    waiting = {}
    for row in conn.execute("SELECT employer,evidence,attempts,retry_at FROM rolewatch_index.discovery_employers"):
        if not (key := employer_key(row["employer"])):
            continue
        kept = waiting.setdefault(key, row)
        if (row["attempts"], row["retry_at"]) > (kept["attempts"], kept["retry_at"]):
            waiting[key] = row
    conn.execute("DELETE FROM rolewatch_index.discovery_employers")
    for key, row in waiting.items():
        conn.execute("""INSERT INTO rolewatch_index.discovery_employers (employer_key,employer,evidence,attempts,retry_at)
                        VALUES (%s,%s,%s,%s,%s)""", (key, row["employer"], row["evidence"], row["attempts"], row["retry_at"]))
