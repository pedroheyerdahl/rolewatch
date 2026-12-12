"""Store one shared embedding per posting version."""

def migrate(conn, _version):
    conn.execute("""
        CREATE EXTENSION IF NOT EXISTS vector;

        -- Version is a content digest and stays the same when dedup moves a posting.
        CREATE TABLE rolewatch_index.embeddings (
            version text PRIMARY KEY,
            model text NOT NULL,
            embedding halfvec NOT NULL
        );
        GRANT SELECT ON rolewatch_index.embeddings TO rolewatch_workspace;
    """)


def location_keys(conn, _version):
    conn.execute("""
        -- The transaction that last saved each read, so matching can find the reads a facts scan may not have seen.
        ALTER TABLE rolewatch_index.saved_facts ADD COLUMN saved_xid xid8 NOT NULL DEFAULT pg_current_xact_id();
        CREATE INDEX saved_facts_saved_xid ON rolewatch_index.saved_facts (saved_xid);
        -- Every write stamps its transaction, also from a worker that started before this migration.
        CREATE FUNCTION rolewatch_index.stamp_saved_xid() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.saved_xid := pg_current_xact_id();
            RETURN NEW;
        END $$;
        CREATE TRIGGER saved_facts_saved_xid BEFORE UPDATE ON rolewatch_index.saved_facts
            FOR EACH ROW EXECUTE FUNCTION rolewatch_index.stamp_saved_xid();

        -- The searches a posting version's location facts leave it in, computed once by the index's facts scan.
        CREATE TABLE rolewatch_index.location_keys (
            opening_id bigint NOT NULL,
            version text NOT NULL,
            revision text NOT NULL,
            board_read boolean NOT NULL,
            -- The posting text's read digests (full and capped), and when each location and detail read under them
            -- that the keys were computed from was saved, so the next scan recomputes keys whose reads changed.
            read_digests text[] NOT NULL,
            reads_saved timestamptz[] NOT NULL,
            -- NULL when every search keeps the version.
            keys text[],
            PRIMARY KEY (opening_id, version)
        );
        CREATE INDEX location_keys_read_digests ON rolewatch_index.location_keys USING gin (read_digests);
        GRANT SELECT ON rolewatch_index.location_keys TO rolewatch_workspace;

        -- The last scan to start, which alone may publish, and the snapshot horizon of the last scan that published:
        -- every read saved by an older transaction is in the keys.
        CREATE TABLE rolewatch_index.location_keys_scan (
            id boolean PRIMARY KEY DEFAULT true CHECK (id),
            scan_id uuid NOT NULL,
            snapshot_xmin xid8 NOT NULL
        );
        GRANT SELECT ON rolewatch_index.location_keys_scan TO rolewatch_workspace;
    """)


def ranking_evidence(conn, _version):
    conn.execute("""
        -- The searches each version's facts confirm, which matching ranks ahead of the searches its facts leave open.
        ALTER TABLE rolewatch_index.location_keys ADD COLUMN confirmed text[] NOT NULL DEFAULT '{}';
        CREATE INDEX location_keys_confirmed ON rolewatch_index.location_keys USING gin (confirmed);

        -- Versions a match ranked before their location was read. The facts reads take them first.
        CREATE TABLE rolewatch_index.read_demand (
            opening_id bigint NOT NULL,
            version text NOT NULL,
            demanded_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (opening_id, version)
        );
    """)


def board_facts_at_read(conn, _version):
    conn.execute("""
        -- Board facts are code, so keys always see the running reader's facts; the keys revision covers that reader.
        -- board_read stays until no running release reads it: the release before this one still filters on it.
        ALTER TABLE rolewatch_index.location_keys ALTER COLUMN board_read SET DEFAULT true;
        -- A screening queued without a version reads the version its posting key now shows.
        GRANT SELECT (version) ON rolewatch_index.posting_presence TO rolewatch_workspace;
    """)


def incremental_location_keys(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.location_keys ADD COLUMN snapshot_xmin xid8 NOT NULL DEFAULT '0';
        ALTER TABLE rolewatch_index.read_demand ADD COLUMN free_checked_at timestamptz;
        ALTER TABLE rolewatch_index.read_demand ADD COLUMN detail_due boolean NOT NULL DEFAULT false;
        ALTER TABLE rolewatch_index.read_demand ADD COLUMN detail_selected_at timestamptz;
        CREATE INDEX read_demand_free ON rolewatch_index.read_demand
            (free_checked_at NULLS FIRST, opening_id, version);
        CREATE INDEX read_demand_detail ON rolewatch_index.read_demand
            (detail_selected_at NULLS FIRST, opening_id, version) WHERE detail_due;
    """)
