"""Read Workday postings from a daily dataset beside our own Workday reads (idx-4g).

The dataset's rows are sightings of employers' own postings, saved under the Workday site that publishes them. A file
never closes a posting: a present posting its site's rows leave out becomes a closure candidate that our own reads
check. The migration also splits the openings that cut-short Workday URL IDs had collapsed, since a Workday posting is
now identified by its requisition and its URL adds only the ID as the URL writes it."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.sources DROP CONSTRAINT sources_origin_check,
            ADD CONSTRAINT sources_origin_check
                CHECK (origin IN ('workspace','harvest','discovery','feed','workday_feed'));
        ALTER TABLE rolewatch_index.posting_presence
            ADD COLUMN closed_at timestamptz,
            ADD COLUMN feed_missing_since timestamptz,
            ADD COLUMN check_due_at timestamptz,
            ADD COLUMN feed_first_seen timestamptz,
            ADD COLUMN read_first_seen timestamptz;
        COMMENT ON COLUMN rolewatch_index.posting_presence.closed_at IS
            'When a read of our own found the posting gone. A dataset sighting older than this never reopens it.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.feed_missing_since IS
            'The snapshot of the first daily dataset file whose rows for this site left the present posting out: a '
            'closure candidate until a read of our own, or a later file, sees it or confirms it gone.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.check_due_at IS
            'When a closure candidate became due an on-demand check, because it passed a workspace cut or sits in an '
            'inbox. The Workday run checks these first.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.feed_first_seen IS
            'When a daily dataset file first saw the posting, so coverage can tell the file''s share from our reads''.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.read_first_seen IS
            'When a read of our own first saw the posting after idx-4g. Null on a posting no dataset saw means our '
            'reads saw it first, before these columns existed.';
        ALTER TABLE rolewatch_index.sources ADD COLUMN feed_read_at timestamptz;
        COMMENT ON COLUMN rolewatch_index.sources.feed_read_at IS
            'The snapshot of the latest daily dataset file that read this site. Our own reads go to the sites it '
            'does not cover first.';
        -- A job card shows "may be closed" while every live copy of its opening is a candidate.
        GRANT SELECT (present, feed_missing_since) ON rolewatch_index.posting_presence TO rolewatch_workspace;
        CREATE INDEX posting_presence_feed_candidates ON rolewatch_index.posting_presence (source_id)
            WHERE present AND feed_missing_since IS NOT NULL;
        CREATE TABLE rolewatch_index.feed_files (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            dataset text NOT NULL,
            published date NOT NULL,
            url text NOT NULL,
            sha256 text NOT NULL,
            snapshot_at timestamptz,
            started_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            summary jsonb,
            UNIQUE (dataset, sha256)
        );
        COMMENT ON TABLE rolewatch_index.feed_files IS
            'Each daily dataset file the index imported, pinned by its hash, with what it added and left out.';
    """)
    from ..index_store import split_collapsed_openings  # The index writer imports the store, which runs migrations.

    split_collapsed_openings(conn, "workday")
