"""Create the shared job index and the ledger identity for global work."""
from ..config import INDEX_SUBJECT, INDEX_WORKSPACE_ID


def migrate(conn, _version):
    conn.execute("""
        CREATE SCHEMA rolewatch_index;

        CREATE TABLE rolewatch_index.sources (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind text NOT NULL,
            url text NOT NULL UNIQUE,
            employer text NOT NULL,
            origin text NOT NULL CHECK (origin IN ('workspace','harvest','discovery','feed')),
            state text NOT NULL DEFAULT 'active' CHECK (state IN ('active','paused','retired')),
            consecutive_failures integer NOT NULL DEFAULT 0,
            last_complete_read timestamptz,
            last_yield integer,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE rolewatch_index.openings (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            identity_keys text[] NOT NULL,
            title text NOT NULL,
            employer text NOT NULL,
            current_version text NOT NULL,
            state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','closed')),
            first_seen timestamptz NOT NULL DEFAULT now(),
            last_seen timestamptz NOT NULL DEFAULT now(),
            closed_at timestamptz,
            published_at timestamptz
        );
        CREATE INDEX openings_identity_keys ON rolewatch_index.openings USING gin (identity_keys);
        CREATE INDEX openings_open ON rolewatch_index.openings (id) WHERE state='open';

        CREATE TABLE rolewatch_index.posting_versions (
            opening_id bigint NOT NULL REFERENCES rolewatch_index.openings(id),
            version text NOT NULL,
            posting jsonb NOT NULL,
            source_id bigint NOT NULL REFERENCES rolewatch_index.sources(id),
            seen_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (opening_id, version)
        );

        CREATE TABLE rolewatch_index.opening_sources (
            opening_id bigint NOT NULL REFERENCES rolewatch_index.openings(id),
            source_id bigint NOT NULL REFERENCES rolewatch_index.sources(id),
            last_seen timestamptz NOT NULL DEFAULT now(),
            present boolean NOT NULL DEFAULT true,
            PRIMARY KEY (opening_id, source_id)
        );
        CREATE INDEX opening_sources_source ON rolewatch_index.opening_sources (source_id) WHERE present;

        CREATE TABLE rolewatch_index.crawl_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            slot timestamptz NOT NULL UNIQUE,
            state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','complete','failed')),
            started_at timestamptz,
            finished_at timestamptz,
            worker_id uuid,
            claim_id uuid,
            lease_expires_at timestamptz
        );

        CREATE TABLE rolewatch_index.crawl_steps (
            run_id bigint NOT NULL REFERENCES rolewatch_index.crawl_runs(id),
            source_id bigint NOT NULL REFERENCES rolewatch_index.sources(id),
            state text NOT NULL CHECK (state IN ('complete','partial','error')),
            seen integer NOT NULL DEFAULT 0,
            new_openings integer NOT NULL DEFAULT 0,
            new_versions integer NOT NULL DEFAULT 0,
            closed integer NOT NULL DEFAULT 0,
            error text,
            duration_ms integer,
            finished_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (run_id, source_id)
        );

        GRANT USAGE ON SCHEMA rolewatch_index TO rolewatch_workspace;
        GRANT SELECT ON ALL TABLES IN SCHEMA rolewatch_index TO rolewatch_workspace;
    """)
    conn.execute("INSERT INTO rolewatch_control.workspaces (id, auth_subject) VALUES (%s, %s)",
                 (INDEX_WORKSPACE_ID, INDEX_SUBJECT))
    from ..index_store import seed_from_workspaces  # index_store imports store, which imports this module.
    seed_from_workspaces(conn)


def register_found_boards(conn, _version):
    """Register the boards of per-user finds made before discovery registered them when it verifies a find."""
    from ..index_store import seed_from_workspaces
    seed_from_workspaces(conn)
