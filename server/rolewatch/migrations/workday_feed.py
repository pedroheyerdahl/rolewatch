"""Read Workday postings from a daily dataset beside our own Workday reads (idx-4g).

The dataset's rows are sightings of employers' own postings, saved under the Workday site that publishes them. A
present posting its site's rows leave out becomes a closure candidate that our own reads check, and count_misses
later lets the third file in a row to leave it out close it. The migration also splits the openings that cut-short Workday URL IDs had collapsed, since a Workday posting is
now identified by its requisition and its URL adds only the ID as the URL writes it."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.sources DROP CONSTRAINT sources_origin_check,
            ADD CONSTRAINT sources_origin_check
                CHECK (origin IN ('workspace','harvest','discovery','feed','workday_feed'));
        ALTER TABLE rolewatch_index.posting_presence
            ADD COLUMN feed_missing_since timestamptz,
            ADD COLUMN check_due_at timestamptz,
            ADD COLUMN feed_first_seen timestamptz,
            ADD COLUMN read_first_seen timestamptz,
            ADD COLUMN feed_owned boolean NOT NULL DEFAULT false;
        COMMENT ON COLUMN rolewatch_index.posting_presence.feed_missing_since IS
            'The snapshot of the first daily dataset file whose rows for this site left the present posting out: a '
            'closure candidate until a read of our own, or a later file, sees it or confirms it gone.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.check_due_at IS
            'When a closure candidate became due an on-demand check, because it passed a workspace cut or sits in an '
            'inbox. The Workday run checks these first.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.feed_first_seen IS
            'When a daily dataset file first saw the posting, so coverage can tell the file''s share from our reads''.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.read_first_seen IS
            'When a read of our own first saw the posting after this column existed.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.feed_owned IS
            'A daily dataset file saved the posting and no read of ours has saved it since, so the file may update '
            'its text. Postings saved before this column came from our reads.';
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
    split_collapsed_openings(conn)


def split_collapsed_openings(conn):
    """Give each Workday posting its own opening again where an alias identity_keys no longer derives had joined
    several. Until 2026-12 Workday URL IDs were cut short, so requisitions such as JR26-51933 and JR26-33311
    shared one alias and hundreds of a tenant's jobs collapsed into one opening without a merge record.

    Each opening's Workday postings are grouped by the keys their saved versions now derive. The group holding the
    current version keeps the opening, with postings merged in by a recorded merge, and every other group moves with its
    versions to a new opening. Workspace links follow the posting they were made for. Returns the new opening IDs
    by the opening each came from."""
    # The index writer imports the store, which runs migrations.
    from ..index_store import _posting_keys, _published_at, _refresh_openings, repair_split_links
    from ..telemetry import event

    split = {}
    for row in conn.execute("""
        SELECT p.opening_id FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state<>'merged'
        WHERE p.posting_key LIKE %s GROUP BY 1 HAVING count(DISTINCT p.posting_key)>1 ORDER BY 1
    """, ("workday:%",)).fetchall():
        opening_id = row["opening_id"]
        opening = conn.execute("SELECT current_version FROM rolewatch_index.openings WHERE id=%s FOR UPDATE",
                               (opening_id,)).fetchone()
        merged = {key for merge in conn.execute("""
            SELECT posting_keys FROM rolewatch_index.opening_merges WHERE into_id=%s AND reversed_at IS NULL""",
            (opening_id,)) for key in merge["posting_keys"]}
        versions = conn.execute("""SELECT version,posting,seen_at FROM rolewatch_index.posting_versions
                                   WHERE opening_id=%s""", (opening_id,)).fetchall()
        groups = {}  # posting key -> the identity keys its versions derive
        for version in versions:
            key = version["posting"]["key"]
            if key.startswith("workday:") and key not in merged:
                groups.setdefault(key, set()).update(_posting_keys(version["posting"]))
        components = []
        for key, keys in groups.items():
            joined = [component for component in components if component["keys"] & keys]
            component = {"postings": {key}, "keys": set(keys)}
            for other in joined:
                components.remove(other)
                component["postings"] |= other["postings"]
                component["keys"] |= other["keys"]
            components.append(component)
        if len(components) < 2:
            continue
        current = next((version["posting"]["key"] for version in versions
                        if version["version"] == opening["current_version"]), None)
        components.sort(key=lambda component: (current not in component["postings"], min(component["postings"])))
        for component in components[1:]:
            held = [version for version in versions if version["posting"]["key"] in component["postings"]]
            latest = max(held, key=lambda version: version["seen_at"])
            published = min(filter(None, (_published_at(version["posting"].get("raw") or {}) for version in held)),
                            default=None)
            new_id = conn.execute("""
                INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version,published_at,
                                                      first_seen)
                VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (sorted(component["keys"]), latest["posting"]["title"], latest["posting"]["company"], latest["version"],
                 published,
                 min(version["seen_at"] for version in held))).fetchone()["id"]
            moved = sorted(component["postings"])
            conn.execute("""UPDATE rolewatch_index.posting_versions SET opening_id=%s
                            WHERE opening_id=%s AND posting->>'key'=ANY(%s)""", (new_id, opening_id, moved))
            conn.execute("""UPDATE rolewatch_index.posting_presence SET opening_id=%s
                            WHERE opening_id=%s AND posting_key=ANY(%s)""", (new_id, opening_id, moved))
            split.setdefault(opening_id, []).append(new_id)
        # The opening keeps only the keys its remaining postings derive, which drops the shortened alias.
        kept = sorted({key for version in conn.execute(
            "SELECT posting FROM rolewatch_index.posting_versions WHERE opening_id=%s", (opening_id,))
            for key in _posting_keys(version["posting"])})
        conn.execute("UPDATE rolewatch_index.openings SET identity_keys=%s WHERE id=%s", (kept, opening_id))
        _refresh_openings(conn, [opening_id, *split[opening_id]])
    if split:
        opening_ids = [opening_id for old, new in split.items() for opening_id in (old, *new)]
        repair_split_links(conn, opening_ids, [], ranked_column=False)
        event("index_openings_split", kind="workday", openings=len(split), new_openings=len(opening_ids) - len(split))
    return split


def resume(conn, _version):
    """Record the row groups an import saved, so a file a deploy stopped resumes rather than starting over."""
    conn.execute("""
        ALTER TABLE rolewatch_index.feed_files ADD COLUMN saved_groups integer NOT NULL DEFAULT 0;
        COMMENT ON COLUMN rolewatch_index.feed_files.saved_groups IS
            'Row groups of the file saved so far, in file order; an import resumes after them.';
    """)


def count_misses(conn, _version):
    """Count the files in a row that left a posting out, so the third closes it until a file lists it again. Existing
    candidates count the finished files from their first miss through the last file that read their site, so a file
    that skipped the site counts no miss."""
    conn.execute("""
        ALTER TABLE rolewatch_index.posting_presence ADD COLUMN feed_misses smallint NOT NULL DEFAULT 0;
        COMMENT ON COLUMN rolewatch_index.posting_presence.feed_missing_since IS
            'The snapshot of the first daily dataset file in a row whose rows for this site left the posting out. A '
            'present posting is a closure candidate; one the third such file closed reopens when a file lists it.';
        COMMENT ON COLUMN rolewatch_index.posting_presence.feed_misses IS
            'Daily dataset files in a row that read the site and left the posting out; the third closes it.';
        -- A file's snapshot is its latest site's, so the file that last read a site is the first at or after it.
        UPDATE rolewatch_index.posting_presence p SET feed_misses=(
            SELECT count(*) FROM rolewatch_index.feed_files f
            WHERE f.finished_at IS NOT NULL AND f.snapshot_at>=p.feed_missing_since AND f.snapshot_at<=(
                SELECT min(l.snapshot_at) FROM rolewatch_index.feed_files l
                WHERE l.finished_at IS NOT NULL AND l.snapshot_at>=s.feed_read_at))
        FROM rolewatch_index.sources s
        WHERE s.id=p.source_id AND p.present AND p.feed_missing_since IS NOT NULL;
    """)
