"""Create the shared job index and the ledger identity for global work."""
from contextlib import suppress

from psycopg import sql

from ..boards import CASE_INSENSITIVE_KINDS, board_name, is_jobgether_repost_board, validate_source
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
    register_found_boards(conn, _version)


def register_found_boards(conn, _version):
    """Seed the index from saved boards at creation and again after per-user discovery."""
    boards = conn.execute("""
        SELECT kind, url FROM sources
        UNION SELECT board->>'kind', board->>'url' FROM discovery_leads
        WHERE board->>'kind' IS NOT NULL AND board->>'url' IS NOT NULL
    """).fetchall()
    for board in boards:
        if is_jobgether_repost_board(board["url"]):
            continue
        with suppress(ValueError):  # An invalid saved board stays out of the index.
            kind, url = board["kind"], board["url"]
            conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin)
                            VALUES (%s,%s,%s,'workspace') ON CONFLICT DO NOTHING""",
                         (kind, validate_source(kind, url), board_name(kind, url)))


def direct_identity_index(conn, _version):
    """Write identity keys straight into their index. Buffered (GIN fastupdate), every lookup also reads the up to 4 MB
    pending list, about 500 pages per key, which made the crawl's identity lookups and retention's pinning slow."""
    conn.execute("ALTER INDEX rolewatch_index.openings_identity_keys SET (fastupdate = off)")
    conn.execute("SELECT gin_clean_pending_list('rolewatch_index.openings_identity_keys')")


def merge_case_twins(conn, _version):
    """Merge boards registered twice in different letter case on a provider that ignores case ("SIXT" and "sixt"),
    which read every such board twice, and keep one source per board from now on.

    The keeper is an active twin over a paused one, then the twin the Workday file reads, else the one read in full
    last, so a board keeps its scheduled reader. A sighting only a twin has moves to
    the keeper with its versions, so merging or unmerging its opening later still finds them by source; one both
    have is already the keeper's. The twin keeps its other versions and crawl history, retired.

    The twins retire first: their row locks hold every save to them until this commits, and the save then finds them
    retired and drops itself, so no sighting lands on a retired twin after its sightings are cleared. A Workday file
    import the previous release runs meanwhile is not fenced, so deploy this between imports."""
    from ..index_store import _refresh_openings

    # The worker keeps saving these boards during the deploy, so wait out a save's row locks, not only the usual 5 s.
    conn.execute("SET LOCAL lock_timeout = '45s'")
    # The joins below read ~530k sightings and their versions, up to ~25 s each on production; the deploy's 60 s
    # statement limit is too tight should one plan badly, and the pre-deploy step allows 20 minutes.
    conn.execute("SET LOCAL statement_timeout = '10min'")
    conn.execute("""
        CREATE TEMP TABLE board_twins ON COMMIT DROP AS
        SELECT id, keeper FROM (
            SELECT id, first_value(id) OVER board AS keeper, row_number() OVER board AS rank
            FROM rolewatch_index.sources WHERE kind=ANY(%(kinds)s) AND state<>'retired'
            WINDOW board AS (PARTITION BY kind, lower(url)
                             ORDER BY state='active' DESC, feed_read_at DESC NULLS LAST,
                                      last_complete_read DESC NULLS LAST, id)
        ) ranked WHERE rank>1
    """, {"kinds": CASE_INSENSITIVE_KINDS})
    # Without statistics the planner guesses thousands of twins and scans every posting version (16 GB) for one join.
    conn.execute("ANALYZE board_twins")
    # A read the previous release saves after this commits is refused too: it only saves a read newer than the
    # source's read_started_at, and no read is newer than infinity.
    conn.execute("""UPDATE rolewatch_index.sources s SET state='retired',read_started_at='infinity',updated_at=now()
                    FROM board_twins t WHERE s.id=t.id""")
    # Each step is its own statement, so a slow one shows in the deploy's error.
    moved = conn.execute("""
        UPDATE rolewatch_index.posting_presence p SET source_id=moved.keeper
        FROM (SELECT DISTINCT ON (t.keeper, lower(p.posting_key)) p.source_id, p.posting_key, t.keeper
              FROM board_twins t JOIN rolewatch_index.posting_presence p ON p.source_id=t.id
              LEFT JOIN rolewatch_index.posting_presence k
                ON k.source_id=t.keeper AND lower(k.posting_key)=lower(p.posting_key)
              WHERE k.source_id IS NULL
              ORDER BY t.keeper, lower(p.posting_key), p.present DESC, p.last_seen DESC) moved
        WHERE (p.source_id,p.posting_key)=(moved.source_id,moved.posting_key)
        RETURNING p.opening_id, moved.source_id AS twin, p.posting_key, moved.keeper""").fetchall()
    conn.execute("""
        UPDATE rolewatch_index.posting_versions v SET source_id=m.keeper
        FROM unnest(%s::bigint[],%s::bigint[],%s::text[],%s::bigint[]) AS m(opening_id,twin,posting_key,keeper)
        WHERE v.opening_id=m.opening_id AND v.source_id=m.twin AND v.posting->>'key'=m.posting_key""",
        [[row[field] for row in moved] for field in ("opening_id", "twin", "posting_key", "keeper")])
    # A sighting both had can show a version the twin saved first: it becomes the keeper's, so a later merge of its
    # opening still finds it by source.
    conn.execute("""
        UPDATE rolewatch_index.posting_versions v SET source_id=t.keeper
        FROM board_twins t JOIN rolewatch_index.posting_presence k ON k.source_id=t.keeper
        WHERE v.source_id=t.id AND (v.opening_id,v.version)=(k.opening_id,k.version)""")
    # A live twin sighting that leaves with the twin settles its opening again: the keeper's newer read found it gone,
    # or the keeper's sighting belongs to another opening (an unmerge returns sightings by exact key).
    settled = [row["opening_id"] for row in conn.execute("""
        SELECT DISTINCT p.opening_id FROM board_twins t
        JOIN rolewatch_index.posting_presence p ON p.source_id=t.id AND p.present
        JOIN rolewatch_index.posting_presence k
          ON k.source_id=t.keeper AND lower(k.posting_key)=lower(p.posting_key)
        WHERE NOT k.present OR k.opening_id<>p.opening_id""")]
    for table in ("posting_presence", "pages_without_posting", "leads"):
        conn.execute(sql.SQL("DELETE FROM rolewatch_index.{} r USING board_twins t WHERE r.source_id=t.id").format(
            sql.Identifier(table)))
    # A dedup merge the old release committed meanwhile keeps its merged opening merged: re-read them under lock.
    _refresh_openings(conn, [row["id"] for row in conn.execute("""
        SELECT id FROM rolewatch_index.openings WHERE id=ANY(%s) AND state<>'merged' ORDER BY id FOR UPDATE""",
        (sorted(set(settled)),))])
    conn.execute(sql.SQL("""CREATE UNIQUE INDEX sources_board_key ON rolewatch_index.sources (lower(url))
                            WHERE kind IN ({}) AND state<>'retired'""").format(
        sql.SQL(",").join(map(sql.Literal, CASE_INSENSITIVE_KINDS))))
    conn.execute("SET LOCAL statement_timeout = '60s'")  # Later migrations keep the deploy's limit.


def resume_fixed_readers(conn, _version):
    """Resume the sources failures paused before their reader was fixed: JobTech's snapshot download (PR 516) and
    Rippling's egress, which Railway's shared IP had refused."""
    conn.execute("""UPDATE rolewatch_index.sources SET state='active',consecutive_failures=0,updated_at=now()
                    WHERE kind IN ('jobtech','rippling') AND state='paused' AND consecutive_failures>0""")


def resume_held_boards(conn, _version):
    """Resume the boards a large drop paused for a review nothing ran. A drop now closes when a later complete read
    confirms it, so their next reads hold and confirm it. A change feed's held removals and extractor sites stay
    paused."""
    conn.execute("""UPDATE rolewatch_index.sources SET state='active',pending_closure=NULL,updated_at=now()
                    WHERE state='paused' AND consecutive_failures<5 AND kind NOT IN ('extracted','jobtech','forem')""")


def retire_employment_feeds(conn, _version):
    """Retire the JobTech (Sweden) and Le Forem (Wallonia) feeds: almost none of their ads hire from where the index's
    users live, and their adapters are gone. An ad another source lists keeps its opening open; the rest close.

    The sources retire first, so a save of them the previous release commits meanwhile is refused (see
    merge_case_twins). The feeds' link keys, which joined an ad to the employer posting it pointed at, go with them."""
    from ..index_store import _refresh_openings

    conn.execute("SET LOCAL statement_timeout = '10min'")
    retired = [row["id"] for row in conn.execute("""
        UPDATE rolewatch_index.sources SET state='retired',read_started_at='infinity',updated_at=now()
        WHERE kind IN ('jobtech','forem') RETURNING id""")]
    affected = [row["opening_id"] for row in conn.execute("""
        DELETE FROM rolewatch_index.posting_presence WHERE source_id=ANY(%s) RETURNING opening_id""", (retired,))]
    for table in ("pages_without_posting", "leads"):
        conn.execute(sql.SQL("DELETE FROM rolewatch_index.{} WHERE source_id=ANY(%s)").format(sql.Identifier(table)),
                     (retired,))
    _refresh_openings(conn, [row["id"] for row in conn.execute("""
        SELECT id FROM rolewatch_index.openings WHERE id=ANY(%s) AND state<>'merged' ORDER BY id FOR UPDATE""",
        (sorted(set(affected)),))])
    conn.execute("""UPDATE rolewatch_index.openings
                    SET identity_keys=ARRAY(SELECT key FROM unnest(identity_keys) AS key
                                            WHERE NOT starts_with(key,'feed-lead:') ORDER BY 1)
                    WHERE array_to_string(identity_keys,' ') LIKE '%%feed-lead:%%'""")
    conn.execute("SET LOCAL statement_timeout = '60s'")  # Later migrations keep the deploy's limit.
