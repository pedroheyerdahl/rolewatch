"""Schema baseline, numbered upgrades, and the checks that a database is current."""
import json
from pathlib import Path
from time import monotonic, sleep

from psycopg.rows import dict_row

from . import index_store, index_text, index_version
from .config import INDEX_WORKSPACE_ID, LOCAL_SUBJECT, LOCAL_WORKSPACE_ID
from .employer_names import employer_key
from .job_store import UNTOUCHED, keep_one_job, undated_digest
from .store import SCHEMA_LOCK, WORKER_SLOT_LOCK, WORKER_SLOT_POLL_SECONDS, db
from .workspace_store import initialize_workspace

# The squash replaced migrations 8 to 78 with one baseline. A database from before it upgrades with the last release
# that still had them (commit 5d5975b) first.
BASELINE = 78


def _install_baseline(conn, version: int):
    if version:
        raise RuntimeError(f"Rolewatch database schema {version} is older than the baseline ({BASELINE}). Upgrade it with "
                           "commit 5d5975b's python -m rolewatch.pilot migrate first.")
    conn.execute("SET LOCAL check_function_bodies = off")
    conn.execute((Path(__file__).with_name("baseline.sql")).read_text())


# Append upgrades as (number, function(conn, version)); each number is the last one + 1 when its PR merges.
def _discovery_cycles(conn, _version):
    conn.execute("""ALTER TABLE rolewatch_index.discovery_searches
                    ADD COLUMN IF NOT EXISTS demand jsonb,
                    ADD COLUMN IF NOT EXISTS result_urls text[],
                    ADD COLUMN IF NOT EXISTS agent_run_id text,
                    ADD COLUMN IF NOT EXISTS parent_search_id bigint REFERENCES rolewatch_index.discovery_searches(id),
                    ADD COLUMN IF NOT EXISTS verified_employers integer;
                    CREATE UNIQUE INDEX IF NOT EXISTS discovery_one_followup ON rolewatch_index.discovery_searches(parent_search_id)
                    WHERE parent_search_id IS NOT NULL;
                    CREATE TABLE IF NOT EXISTS rolewatch_index.discovery_exact_postings (
                        source_id bigint NOT NULL REFERENCES rolewatch_index.sources(id),
                        posting_key text NOT NULL,
                        search_id bigint NOT NULL REFERENCES rolewatch_index.discovery_searches(id),
                        checked_at timestamptz,
                        attempted_at timestamptz,
                        PRIMARY KEY (source_id, posting_key)
                    );
                    CREATE INDEX IF NOT EXISTS discovery_exact_search ON rolewatch_index.discovery_exact_postings(search_id)""")


def _indexed_queue(conn, _version):
    conn.execute("""ALTER TABLE assessments ADD COLUMN recheck boolean DEFAULT false NOT NULL,
                                             ADD COLUMN queued_at timestamptz DEFAULT now() NOT NULL;
                     UPDATE assessments a SET queued_at=r.created_at,
                         priority_requested=a.priority_requested OR (r.kind='search' AND r.scheduled_for IS NULL),
                         recheck=EXISTS (SELECT FROM assessments prior
                             WHERE (prior.workspace_id,prior.job_id)=(a.workspace_id,a.job_id)
                               AND prior.version<>a.version AND prior.result IS NOT NULL)
                     FROM runs r WHERE a.state='queued' AND (r.workspace_id,r.id)=(a.workspace_id,a.run_id);
                     CREATE INDEX assessments_queue ON assessments
                         (workspace_id,priority_requested,recheck,queued_at,version) WHERE state='queued';
                     CREATE INDEX assessments_running ON assessments (workspace_id) WHERE state='running';
                     DROP INDEX assessments_ready_by_workspace,assessments_retirable_input""")


def _drop_unused(conn, _version):
    conn.execute("""ALTER TABLE public.runs DROP COLUMN IF EXISTS lease_expires_at;
                    ALTER TABLE public.assessments DROP COLUMN IF EXISTS lease_expires_at;
                    ALTER TABLE rolewatch_index.crawl_runs DROP COLUMN IF EXISTS lease_expires_at;
                    ALTER TABLE rolewatch_index.discovery_employers DROP COLUMN IF EXISTS evidence;
                    DROP TABLE IF EXISTS public.run_postings, rolewatch_index.extractors;
                    UPDATE public.runs SET kind='search' WHERE kind IN ('live','links');
                    DROP INDEX IF EXISTS public.runs_recent, public.runs_search_recent;
                    CREATE INDEX runs_recent ON public.runs (workspace_id, created_at DESC, id DESC);
                    DROP INDEX IF EXISTS public.assessments_workday_hold;
                    CREATE INDEX assessments_workday_hold ON public.assessments (workspace_id)
                    WHERE state='complete' AND result ? 'detail_pending'""")


def _title_similarity(conn, _version):
    conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")


def _drop_review_state(conn, _version):
    # Nothing asks a person to accept a result since December 5. The jobs that waited on one keep their result, and a job
    # someone declined keeps its own status.
    conn.execute("""UPDATE public.assessments SET result=result-'review_question',
                        state=CASE state WHEN 'review' THEN 'complete' ELSE state END
                    WHERE state='review' OR result ? 'review_question';
                    UPDATE public.assessments SET state='cancelled',result=NULL,review=NULL WHERE review IS NOT NULL""")


# Jobs saved before the shared index carry their board payload instead of an index version. The ones the index knows get
# the version they were read from, the ones a person decided on stay as they are, and the rest are deleted.
_OLD_JOB = "NOT j.posting ? 'index_board_version'"


# The index openings a job linked to until migration 89, followed through merges to the opening that carries them.
_LINKED = "EXISTS (SELECT FROM index_job_openings x WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id))"
_LINKED_OPENINGS = """WITH RECURSIVE lineage(id,state,merged_into) AS (
            SELECT o.id,o.state,o.merged_into FROM index_job_openings x JOIN rolewatch_index.openings o ON o.id=x.opening_id
            WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id)
            UNION ALL
            SELECT o.id,o.state,o.merged_into FROM lineage l JOIN rolewatch_index.openings o ON o.id=l.merged_into
        )"""


def _retire_old_jobs(conn, _version):
    # The jobs' own reference looks each deleted job up among the copies that name it. Built before any job changes: an
    # index built after them stays unused until the transaction ends.
    conn.execute("""CREATE INDEX jobs_duplicate_of ON jobs(workspace_id,duplicate_of) WHERE duplicate_of IS NOT NULL;
                    ALTER TABLE covered_companies ADD COLUMN source_id bigint REFERENCES rolewatch_index.sources(id)""")
    for board in conn.execute("""SELECT w.workspace_id,w.name,i.id FROM sources w JOIN rolewatch_index.sources i
                                 ON i.kind=w.kind AND lower(i.url)=lower(w.url) AND i.state<>'retired'
                                 WHERE w.watched""").fetchall():
        conn.execute("""INSERT INTO covered_companies(workspace_id,key,name,source_id) VALUES (%s,%s,%s,%s)
                        ON CONFLICT (workspace_id,key) DO UPDATE SET source_id=excluded.source_id""",
                     (board["workspace_id"], employer_key(board["name"]), board["name"], board["id"]))
    conn.execute(f"""
        CREATE TEMP TABLE converted_jobs ON COMMIT DROP AS
        SELECT j.workspace_id,j.id,COALESCE(
            (SELECT p.version FROM rolewatch_index.posting_presence p WHERE p.posting_key=j.posting->>'key'
             ORDER BY p.present DESC,p.source_id LIMIT 1),
            ({_LINKED_OPENINGS} SELECT o.current_version FROM lineage l JOIN rolewatch_index.openings o USING (id)
             WHERE l.state<>'merged' ORDER BY l.state='open' DESC,l.id LIMIT 1)) AS version
        FROM jobs j WHERE {_OLD_JOB} AND j.status='Not applied yet' AND {_LINKED};
        UPDATE jobs j SET posting=(j.posting - 'raw') || jsonb_build_object('index_board_version',c.version)
            || CASE WHEN jsonb_typeof(j.posting#>'{{raw,publisher}}')='object'
                    THEN jsonb_build_object('raw',jsonb_build_object('publisher',j.posting#>'{{raw,publisher}}')) ELSE '{{}}' END
        FROM converted_jobs c WHERE (j.workspace_id,j.id)=(c.workspace_id,c.id) AND c.version IS NOT NULL;
        UPDATE assessments a SET input=jsonb_set(a.input,'{{posting}}',
            ((a.input->'posting') - 'board_facts') || jsonb_build_object('index_board_version',c.version))
        FROM converted_jobs c WHERE (a.workspace_id,a.job_id)=(c.workspace_id,c.id) AND c.version IS NOT NULL
          AND a.input ? 'posting' AND NOT a.input->'posting' ? 'index_board_version'""")
    conn.execute(f"""
        CREATE TEMP TABLE deleted_jobs ON COMMIT DROP AS
        SELECT j.workspace_id,j.id FROM jobs j WHERE {_OLD_JOB} AND {UNTOUCHED} AND NOT {_LINKED};
        UPDATE jobs j SET duplicate_of=NULL FROM deleted_jobs d WHERE (j.workspace_id,j.duplicate_of)=(d.workspace_id,d.id);
        DROP TABLE job_sources,sources;
        DELETE FROM assessments a USING deleted_jobs d WHERE (a.workspace_id,a.job_id)=(d.workspace_id,d.id);
        DELETE FROM jobs j USING deleted_jobs d WHERE (j.workspace_id,j.id)=(d.workspace_id,d.id);
        DROP INDEX jobs_duplicate_of;
        ALTER TABLE rolewatch_index.sources DROP COLUMN last_watched_read""")


def _opening_work(conn, _version):
    # A plain insert per change: a job deletes only the entries it read, so a change made meanwhile is never lost.
    conn.execute("""CREATE TABLE rolewatch_index.opening_work (
                        job text NOT NULL,
                        id bigint GENERATED ALWAYS AS IDENTITY,
                        opening_id bigint NOT NULL,
                        PRIMARY KEY (job, id)
                    );
                    CREATE TABLE rolewatch_index.opening_work_revisions (
                        job text PRIMARY KEY,
                        revision text NOT NULL,
                        reads_before xid8 DEFAULT '0'::xid8 NOT NULL
                    );
                    CREATE FUNCTION rolewatch_index.queue_opening_work() RETURNS trigger LANGUAGE plpgsql AS $$
                        BEGIN
                            IF TG_TABLE_NAME = 'openings' THEN
                                INSERT INTO rolewatch_index.opening_work (job,opening_id)
                                VALUES ('embeddings',NEW.id),('locations',NEW.id),('location_keys',NEW.id);
                            ELSE
                                INSERT INTO rolewatch_index.opening_work (job,opening_id)
                                VALUES ('locations',NEW.opening_id),('location_keys',NEW.opening_id);
                            END IF;
                            RETURN NULL;
                        END $$;
                    CREATE TRIGGER openings_added_work AFTER INSERT ON rolewatch_index.openings
                        FOR EACH ROW EXECUTE FUNCTION rolewatch_index.queue_opening_work();
                    CREATE TRIGGER openings_changed_work AFTER UPDATE ON rolewatch_index.openings
                        FOR EACH ROW WHEN ((OLD.state,OLD.current_version) IS DISTINCT FROM (NEW.state,NEW.current_version))
                        EXECUTE FUNCTION rolewatch_index.queue_opening_work();
                    CREATE TRIGGER board_facts_added_work AFTER INSERT ON rolewatch_index.version_board_facts
                        FOR EACH ROW EXECUTE FUNCTION rolewatch_index.queue_opening_work();
                    CREATE TRIGGER board_facts_changed_work AFTER UPDATE ON rolewatch_index.version_board_facts
                        FOR EACH ROW WHEN ((OLD.opening_id,OLD.revision,OLD.location_digest)
                                           IS DISTINCT FROM (NEW.opening_id,NEW.revision,NEW.location_digest))
                        EXECUTE FUNCTION rolewatch_index.queue_opening_work()""")


def _drop_invitations(conn, _version):
    conn.execute("""ALTER TABLE public.assessments DROP CONSTRAINT assessments_input_required, DROP COLUMN review,
                        ADD CONSTRAINT assessments_input_required CHECK (input IS NOT NULL OR state IN ('cancelled','superseded'));
                    DROP TABLE rolewatch_control.invitations, rolewatch_control.invite_requests;
                    ALTER TABLE rolewatch_control.workspaces DROP COLUMN invite_source""")


def _location_key_lists(conn, _version):
    # The keys change place, not value, so matching keeps its location filter from the first query after the deploy.
    conn.execute("SET LOCAL statement_timeout = '10min'")
    conn.execute("""CREATE TABLE rolewatch_index.location_key_lists (
                        id uuid PRIMARY KEY,
                        revision text NOT NULL,
                        keys text[],
                        confirmed text[] NOT NULL
                    );
                    ALTER TABLE rolewatch_index.location_keys RENAME TO location_keys_old;
                    ALTER INDEX rolewatch_index.location_keys_pkey RENAME TO location_keys_old_pkey;
                    CREATE TABLE rolewatch_index.location_keys (
                        opening_id bigint NOT NULL,
                        snapshot_xmin xid8 NOT NULL,
                        list_id uuid NOT NULL,
                        version text NOT NULL,
                        reads_saved timestamptz[] NOT NULL
                    );
                    INSERT INTO rolewatch_index.location_keys (opening_id,snapshot_xmin,list_id,version,reads_saved)
                    SELECT k.opening_id,k.snapshot_xmin,md5(ROW(k.revision,k.keys,k.confirmed)::text)::uuid,k.version,k.reads_saved
                    FROM rolewatch_index.location_keys_old k
                    JOIN rolewatch_index.openings o ON (o.id,o.current_version)=(k.opening_id,k.version);
                    INSERT INTO rolewatch_index.location_key_lists (id,revision,keys,confirmed)
                    SELECT DISTINCT md5(ROW(revision,keys,confirmed)::text)::uuid,revision,keys,confirmed
                    FROM rolewatch_index.location_keys_old;
                    DROP TABLE rolewatch_index.location_keys_old;
                    ALTER TABLE rolewatch_index.location_keys ADD PRIMARY KEY (opening_id);
                    CREATE INDEX location_keys_list ON rolewatch_index.location_keys (list_id);
                    GRANT SELECT ON rolewatch_index.location_keys,rolewatch_index.location_key_lists TO rolewatch_workspace;
                    ANALYZE rolewatch_index.location_keys,rolewatch_index.location_key_lists""")


def _open_postings(conn, _version):
    # Matching reads every open opening's current text, and retention drops the embeddings none of them shows. A deferred
    # trigger keeps this copy, since a save adds an opening before the version it shows. It runs at commit, by when the
    # transaction may have taken the workspace role again, so it writes as the owner.
    conn.execute("SET LOCAL statement_timeout = '10min'")
    conn.execute("""CREATE TABLE rolewatch_index.open_postings (
                        opening_id bigint PRIMARY KEY,
                        version text NOT NULL,
                        embedding_key text NOT NULL
                    );
                    CREATE FUNCTION rolewatch_index.show_open_posting() RETURNS trigger LANGUAGE plpgsql
                        SECURITY DEFINER SET search_path = pg_catalog AS $$
                        BEGIN
                            DELETE FROM rolewatch_index.open_postings p WHERE p.opening_id=COALESCE(NEW.id,OLD.id)
                                AND NOT EXISTS (SELECT FROM rolewatch_index.openings o WHERE o.id=p.opening_id AND o.state='open');
                            INSERT INTO rolewatch_index.open_postings (opening_id,version,embedding_key)
                            SELECT v.opening_id,v.version,v.embedding_key FROM rolewatch_index.openings o
                            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                            WHERE o.id=NEW.id AND o.state='open'
                            ON CONFLICT (opening_id) DO UPDATE SET version=EXCLUDED.version,embedding_key=EXCLUDED.embedding_key;
                            RETURN NULL;
                        END $$;
                    CREATE CONSTRAINT TRIGGER openings_added_posting AFTER INSERT OR DELETE ON rolewatch_index.openings
                        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION rolewatch_index.show_open_posting();
                    CREATE CONSTRAINT TRIGGER openings_changed_posting AFTER UPDATE ON rolewatch_index.openings
                        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                        WHEN ((OLD.state,OLD.current_version) IS DISTINCT FROM (NEW.state,NEW.current_version))
                        EXECUTE FUNCTION rolewatch_index.show_open_posting();
                    INSERT INTO rolewatch_index.open_postings (opening_id,version,embedding_key)
                    SELECT v.opening_id,v.version,v.embedding_key FROM rolewatch_index.openings o
                    JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                    WHERE o.state='open';
                    CREATE INDEX open_postings_embedding_key ON rolewatch_index.open_postings (embedding_key);
                    GRANT SELECT ON rolewatch_index.open_postings TO rolewatch_workspace;
                    ANALYZE rolewatch_index.open_postings""")


def _one_job_per_opening(conn, _version):
    # Each job names the one opening it is: of those it links to, one still open, then the one that holds its own
    # posting. A decided job saved without a link gets the opening that
    # holds its posting, else the only one that shares its keys.
    conn.execute("SET LOCAL statement_timeout = '10min'")
    conn.execute("""
        CREATE TEMP TABLE job_links ON COMMIT DROP AS
        WITH RECURSIVE lineage(workspace_id,job_id,ranked,id,state,merged_into) AS (
            SELECT x.workspace_id,x.job_id,x.ranked,o.id,o.state,o.merged_into
            FROM index_job_openings x JOIN rolewatch_index.openings o ON o.id=x.opening_id
            UNION ALL
            SELECT l.workspace_id,l.job_id,l.ranked,o.id,o.state,o.merged_into
            FROM lineage l JOIN rolewatch_index.openings o ON o.id=l.merged_into
        ), linked AS (
            SELECT DISTINCT ON (l.workspace_id,l.job_id) l.workspace_id,l.job_id,l.id AS opening_id,
                   bool_or(l.ranked) OVER (PARTITION BY l.workspace_id,l.job_id) AS ranked
            FROM lineage l JOIN jobs j ON (j.workspace_id,j.id)=(l.workspace_id,l.job_id)
            WHERE l.merged_into IS NULL
            ORDER BY l.workspace_id,l.job_id,l.state='open' DESC,EXISTS (
                SELECT FROM rolewatch_index.posting_presence p
                WHERE p.posting_key=j.posting->>'key' AND p.opening_id=l.id) DESC,l.id
        )
        SELECT * FROM linked
        UNION ALL
        SELECT j.workspace_id,j.id,COALESCE(
                   (SELECT min(p.opening_id) FROM rolewatch_index.posting_presence p
                    WHERE p.posting_key=j.posting->>'key' HAVING count(DISTINCT p.opening_id)=1),
                   (SELECT min(o.id) FROM rolewatch_index.openings o
                    WHERE o.identity_keys && j.identity_keys AND o.merged_into IS NULL HAVING count(*)=1)),false
        FROM jobs j WHERE NOT EXISTS (SELECT FROM linked l WHERE (l.workspace_id,l.job_id)=(j.workspace_id,j.id));
        ANALYZE job_links;
        DROP TABLE index_job_openings;
        DROP INDEX jobs_status,jobs_with_review_fingerprint;
        ALTER TABLE jobs ADD COLUMN opening_id bigint, ADD COLUMN ranked boolean DEFAULT false NOT NULL""")
    # An undecided job keeps only what its card shows. The index has the rest.
    conn.execute("""UPDATE jobs j SET opening_id=l.opening_id,ranked=l.ranked,posting=CASE
                        WHEN j.status='Not applied yet' THEN j.posting - %s::text[] ELSE j.posting END
                    FROM job_links l WHERE (l.workspace_id,l.job_id)=(j.workspace_id,j.id)""",
                 (["title", "company", "url", "employer_key", "salary_cap", "source_facts", "location_scope",
                   "required_languages", "raw", "workday_posting_key"],))
    # The jobs' reference to their copies goes first, so a deleted job looks up none.
    conn.execute("ALTER TABLE jobs DROP COLUMN identity_keys, DROP COLUMN duplicate_of")
    keep_one_job(conn, [row["opening_id"] for row in conn.execute("""
        SELECT DISTINCT opening_id FROM jobs WHERE opening_id IS NOT NULL GROUP BY workspace_id,opening_id HAVING count(*)>1""")],
                 shown="o.current_version")
    conn.execute("""CREATE INDEX jobs_status ON jobs(workspace_id,status);
                    CREATE INDEX jobs_with_review_fingerprint ON jobs(workspace_id) WHERE review_fingerprint IS NOT NULL;
                    ALTER TABLE jobs
                        ADD CONSTRAINT jobs_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES rolewatch_index.openings(id),
                        ADD CONSTRAINT jobs_one_per_opening UNIQUE (opening_id,workspace_id) DEFERRABLE INITIALLY DEFERRED""")


def _output_versioned_facts(conn, _version):
    # A reader or rules change now rereads in the background and saves only what differs, so no row carries a revision.
    # The two revision columns stay, unused, until the next migration.
    conn.execute("""ALTER TABLE rolewatch_index.board_facts_reader
                        ADD COLUMN read_through text DEFAULT '';
                    COMMENT ON COLUMN rolewatch_index.board_facts_reader.read_through IS
                        'The last version the running reader read again. Null once it has read them all.';
                    ALTER TABLE rolewatch_index.location_key_lists ALTER COLUMN revision DROP NOT NULL;
                    DROP INDEX rolewatch_index.version_board_facts_revision;
                    ALTER TABLE rolewatch_index.version_board_facts
                        ALTER COLUMN revision DROP NOT NULL, DROP COLUMN location_checked;
                    DROP TRIGGER board_facts_changed_work ON rolewatch_index.version_board_facts;
                    CREATE TRIGGER board_facts_changed_work AFTER UPDATE ON rolewatch_index.version_board_facts
                        FOR EACH ROW WHEN ((OLD.opening_id,OLD.location_digest,OLD.facts)
                                           IS DISTINCT FROM (NEW.opening_id,NEW.location_digest,NEW.facts))
                        EXECUTE FUNCTION rolewatch_index.queue_opening_work()""")


def _drop_revisions(conn, _version):
    conn.execute("""ALTER TABLE rolewatch_index.version_board_facts DROP COLUMN revision;
                    ALTER TABLE rolewatch_index.location_key_lists DROP COLUMN revision""")


def _seen_jobs(conn, _version):
    conn.execute("""CREATE INDEX jobs_seen ON jobs (workspace_id)
                    WHERE surfaced_at IS NOT NULL OR restore_override IS NOT NULL OR status<>'Not applied yet';
                    DROP INDEX jobs_with_review_fingerprint""")


def _posting_codes(conn, _version):
    # Each open posting carries a short code of its embedding, so matching compares every text without reading the
    # embeddings. Three signs per dimension: of the value, and of the value .03 lower and higher. On 58,000 production
    # embeddings and 29 briefs that kept 99.8% of a match's candidates, where one sign kept 97.9% (2026-12-23).
    conn.execute("SET LOCAL statement_timeout = '15min'")
    conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")  # The hosted container's shared memory is too small.
    conn.execute("SET LOCAL work_mem = '512MB'")
    conn.execute("""CREATE FUNCTION rolewatch_index.embedding_code(embedding public.halfvec) RETURNS bit varying
                        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
                        RETURN public.binary_quantize(embedding)
                            || public.binary_quantize(embedding OPERATOR(public.-) array_fill(.03::real,ARRAY[public.vector_dims(embedding)])::public.halfvec)
                            || public.binary_quantize(embedding OPERATOR(public.+) array_fill(.03::real,ARRAY[public.vector_dims(embedding)])::public.halfvec);
                    LOCK TABLE rolewatch_index.open_postings IN ACCESS EXCLUSIVE MODE;
                    ALTER TABLE rolewatch_index.open_postings RENAME TO open_postings_uncoded;
                    CREATE TABLE rolewatch_index.open_postings AS
                        SELECT p.opening_id,p.version,p.embedding_key,rolewatch_index.embedding_code(e.embedding) AS code
                        FROM rolewatch_index.open_postings_uncoded p
                        LEFT JOIN rolewatch_index.embeddings e ON e.text_digest=p.embedding_key;
                    DROP TABLE rolewatch_index.open_postings_uncoded;
                    ALTER TABLE rolewatch_index.open_postings ADD PRIMARY KEY (opening_id),
                        ALTER version SET NOT NULL, ALTER embedding_key SET NOT NULL;
                    CREATE INDEX open_postings_embedding_key ON rolewatch_index.open_postings (embedding_key);
                    GRANT SELECT ON rolewatch_index.open_postings TO rolewatch_workspace;
                    ANALYZE rolewatch_index.open_postings;
                    CREATE OR REPLACE FUNCTION rolewatch_index.show_open_posting() RETURNS trigger LANGUAGE plpgsql
                        SECURITY DEFINER SET search_path = pg_catalog AS $$
                        BEGIN
                            DELETE FROM rolewatch_index.open_postings p WHERE p.opening_id=COALESCE(NEW.id,OLD.id)
                                AND NOT EXISTS (SELECT FROM rolewatch_index.openings o WHERE o.id=p.opening_id AND o.state='open');
                            INSERT INTO rolewatch_index.open_postings (opening_id,version,embedding_key,code)
                            SELECT v.opening_id,v.version,v.embedding_key,rolewatch_index.embedding_code(e.embedding)
                            FROM rolewatch_index.openings o
                            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                            LEFT JOIN rolewatch_index.embeddings e ON e.text_digest=v.embedding_key
                            WHERE o.id=NEW.id AND o.state='open'
                            ON CONFLICT (opening_id) DO UPDATE
                                SET version=EXCLUDED.version,embedding_key=EXCLUDED.embedding_key,code=EXCLUDED.code;
                            RETURN NULL;
                        END $$""")


# Postings and board facts the reshape copies at a time, and those its dictionaries are trained on.
VERSIONS_PER_COPY = 10_000
DICTIONARY_SAMPLE = 10_000


def _packed_versions(conn, _version):
    # Each version becomes one row with a number for its name, holding its posting and its board facts compressed. The
    # rows are read and written in the order they were saved.
    _rewrite_settings(conn)
    conn.execute("""LOCK TABLE rolewatch_index.posting_versions,rolewatch_index.version_board_facts IN SHARE MODE;
                    ALTER TABLE rolewatch_index.text_dictionaries ADD COLUMN kind text NOT NULL DEFAULT 'description';
                    ALTER TABLE rolewatch_index.text_dictionaries ALTER COLUMN kind DROP DEFAULT;
                    CREATE TABLE rolewatch_index.packed_versions (
                        id bigint NOT NULL GENERATED BY DEFAULT AS IDENTITY (SEQUENCE NAME rolewatch_index.posting_versions_id_seq),
                        opening_id bigint NOT NULL,
                        source_id bigint NOT NULL,
                        version bytea NOT NULL,
                        posting bytea NOT NULL,
                        facts bytea NOT NULL,
                        read_digest bytea NOT NULL,
                        embedding_key bytea NOT NULL,
                        location_digest bytea,
                        description_digest bytea,
                        trimmed text
                    )""")
    sample = conn.execute("""
        SELECT v.posting::text AS posting,b.facts::text AS facts
        FROM rolewatch_index.posting_versions v TABLESAMPLE SYSTEM ((
            SELECT least(100,100.0*%s/greatest(reltuples,1)) FROM pg_class WHERE oid='rolewatch_index.posting_versions'::regclass))
        LEFT JOIN rolewatch_index.version_board_facts b USING (opening_id,version)""", (DICTIONARY_SAMPLE,)).fetchall()
    for kind in (index_text.POSTING, index_text.FACTS):
        index_text.train(conn, [row[kind] for row in sample], kind)
    _copy_versions(conn)
    conn.execute("""DROP TABLE rolewatch_index.version_board_facts,rolewatch_index.posting_versions;
                    ALTER TABLE rolewatch_index.packed_versions RENAME TO posting_versions;
                    ALTER TABLE rolewatch_index.posting_versions
                        ADD PRIMARY KEY (id), ADD UNIQUE (version,opening_id),
                        ADD FOREIGN KEY (opening_id) REFERENCES rolewatch_index.openings(id),
                        ADD FOREIGN KEY (source_id) REFERENCES rolewatch_index.sources(id),
                        ADD FOREIGN KEY (description_digest) REFERENCES rolewatch_index.texts(digest);
                    CREATE INDEX posting_versions_opening ON rolewatch_index.posting_versions (opening_id);
                    CREATE INDEX posting_versions_description_digest ON rolewatch_index.posting_versions (description_digest);
                    CREATE INDEX posting_versions_read_digest ON rolewatch_index.posting_versions (read_digest);
                    CREATE INDEX posting_versions_location_digest ON rolewatch_index.posting_versions (location_digest);
                    GRANT SELECT ON rolewatch_index.posting_versions TO rolewatch_workspace;
                    ANALYZE rolewatch_index.posting_versions;
                    CREATE TRIGGER posting_versions_changed_work AFTER UPDATE ON rolewatch_index.posting_versions
                        FOR EACH ROW WHEN (NEW.trimmed IS NULL
                                           AND (OLD.location_digest,OLD.facts) IS DISTINCT FROM (NEW.location_digest,NEW.facts))
                        EXECUTE FUNCTION rolewatch_index.queue_opening_work();
                    -- A reread cut short starts over, since the versions have a new order.
                    ALTER TABLE rolewatch_index.board_facts_reader ALTER COLUMN read_through DROP DEFAULT,
                        ALTER COLUMN read_through TYPE bigint USING CASE WHEN read_through IS NOT NULL THEN 0 END,
                        ALTER COLUMN read_through SET DEFAULT 0""")


def _rewrite_settings(conn):
    # The hosted container's shared memory is too small for parallel plans and builds. A rewrite waits longer than usual for
    # its locks, since the release before it cannot read what the first of them left.
    conn.execute("""SET LOCAL statement_timeout = '15min';
                    SET LOCAL lock_timeout = '1min';
                    SET LOCAL max_parallel_workers_per_gather = 0;
                    SET LOCAL max_parallel_maintenance_workers = 0""")


def _copy_versions(conn):
    kinds = {row["id"]: row["kind"] for row in conn.execute("SELECT id,kind FROM rolewatch_index.sources")}
    pack = {kind: index_text.compressor(conn, kind) for kind in (index_text.POSTING, index_text.FACTS)}
    # The facts are looked up one by one: a join of the whole tables would spill more than temp_file_limit. Reading them
    # once first, in order, brings them into memory.
    conn.execute("SET LOCAL enable_indexonlyscan = off")
    conn.execute("SELECT count(*) FROM rolewatch_index.version_board_facts")
    conn.execute("SET LOCAL enable_hashjoin = off; SET LOCAL enable_mergejoin = off")
    with conn.cursor(name="versions", binary=True, row_factory=dict_row) as versions, conn.cursor() as cursor:
        versions.execute("""
            SELECT v.opening_id,v.source_id,decode(v.version,'hex') AS version,(v.posting-'trimmed')::text AS posting,
                   b.facts::text AS facts,decode(v.read_digest,'hex') AS read_digest,
                   decode(v.embedding_key,'hex') AS embedding_key,decode(b.location_digest,'hex') AS location_digest,
                   v.description_digest,v.posting->>'trimmed' AS trimmed
            FROM rolewatch_index.posting_versions v
            LEFT JOIN rolewatch_index.version_board_facts b USING (opening_id,version)""")
        columns = [column.name for column in versions.description]
        while rows := versions.fetchmany(VERSIONS_PER_COPY):
            _read_missing_facts(conn, [row for row in rows if row["facts"] is None], kinds)
            for kind, compressor in pack.items():
                packed = compressor.multi_compress_to_buffer([row[kind].encode() for row in rows], threads=-1)
                for row, frame in zip(rows, packed, strict=True):
                    row[kind] = frame.tobytes()
            with cursor.copy(f"COPY rolewatch_index.packed_versions ({','.join(columns)}) FROM STDIN (FORMAT BINARY)") as copy:
                copy.set_types(["int8", "int8", *["bytea"] * 7, "text"])
                for row in rows:
                    copy.write_row(tuple(row.values()))
    conn.execute("RESET enable_indexonlyscan; RESET enable_hashjoin; RESET enable_mergejoin")


def _read_missing_facts(conn, rows, kinds):
    """Give the versions saved without board facts the reader's, so every version has them."""
    if not rows:
        return
    bodies = {row["digest"]: row["body"] for row in conn.execute(
        "SELECT digest,body FROM rolewatch_index.texts WHERE digest=ANY(%s)", ([row["description_digest"] for row in rows],))}
    for row in rows:
        posting = json.loads(row["posting"])
        facts = index_version.read_board_facts(kinds[row["source_id"]], posting)
        row["facts"] = json.dumps(facts, ensure_ascii=False)
        if row["trimmed"] is None:
            posting["description"] = index_text.decode(conn, bodies[row["description_digest"]])
            if digest := index_store.location_digest(posting, facts):
                row["location_digest"] = bytes.fromhex(digest)
    conn.execute("""INSERT INTO rolewatch_index.opening_work (job,opening_id)
                    SELECT job,id FROM unnest(ARRAY['locations','location_keys']) job,unnest(%s::bigint[]) id""",
                 ([row["opening_id"] for row in rows if row["trimmed"] is None],))


def _numbered_versions(conn, _version):
    # Everything in the index that named a version by its digest names it by its number. Zero stands for one that is gone.
    _rewrite_settings(conn)
    conn.execute("""CREATE FUNCTION rolewatch_index.version_number(opening bigint, digest text) RETURNS bigint LANGUAGE plpgsql STABLE AS $$
                        BEGIN
                            RETURN (SELECT v.id FROM rolewatch_index.posting_versions v
                                    WHERE v.version=decode(digest,'hex') AND v.opening_id=opening);
                        END $$;
                    DROP TRIGGER openings_changed_work ON rolewatch_index.openings;
                    DROP TRIGGER openings_changed_posting ON rolewatch_index.openings;
                    ALTER TABLE rolewatch_index.openings
                        ALTER current_version TYPE bigint USING COALESCE(rolewatch_index.version_number(id,current_version),0),
                        ALTER signed_version TYPE bigint USING rolewatch_index.version_number(id,signed_version);
                    ALTER TABLE rolewatch_index.openings RENAME current_version TO current_version_id;
                    ALTER TABLE rolewatch_index.openings RENAME signed_version TO signed_version_id;
                    ALTER TABLE rolewatch_index.posting_presence
                        ALTER version TYPE bigint USING COALESCE(rolewatch_index.version_number(opening_id,version),0);
                    ALTER TABLE rolewatch_index.posting_presence RENAME version TO version_id;
                    ALTER TABLE rolewatch_index.open_postings
                        ALTER version TYPE bigint USING COALESCE(rolewatch_index.version_number(opening_id,version),0),
                        ALTER embedding_key TYPE bytea USING decode(embedding_key,'hex');
                    ALTER TABLE rolewatch_index.open_postings RENAME version TO version_id;
                    ALTER TABLE rolewatch_index.location_keys
                        ALTER version TYPE bigint USING COALESCE(rolewatch_index.version_number(opening_id,version),0);
                    ALTER TABLE rolewatch_index.location_keys RENAME version TO version_id;
                    DELETE FROM rolewatch_index.read_demand WHERE rolewatch_index.version_number(opening_id,version) IS NULL;
                    ALTER TABLE rolewatch_index.read_demand
                        ALTER version TYPE bigint USING rolewatch_index.version_number(opening_id,version);
                    ALTER TABLE rolewatch_index.read_demand RENAME version TO version_id;
                    DROP FUNCTION rolewatch_index.version_number;
                    CREATE TRIGGER openings_changed_work AFTER UPDATE ON rolewatch_index.openings
                        FOR EACH ROW WHEN ((OLD.state,OLD.current_version_id) IS DISTINCT FROM (NEW.state,NEW.current_version_id))
                        EXECUTE FUNCTION rolewatch_index.queue_opening_work();
                    CREATE CONSTRAINT TRIGGER openings_changed_posting AFTER UPDATE ON rolewatch_index.openings
                        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                        WHEN ((OLD.state,OLD.current_version_id) IS DISTINCT FROM (NEW.state,NEW.current_version_id))
                        EXECUTE FUNCTION rolewatch_index.show_open_posting();
                    CREATE OR REPLACE FUNCTION rolewatch_index.show_open_posting() RETURNS trigger LANGUAGE plpgsql
                        SECURITY DEFINER SET search_path = pg_catalog AS $$
                        BEGIN
                            DELETE FROM rolewatch_index.open_postings p WHERE p.opening_id=COALESCE(NEW.id,OLD.id)
                                AND NOT EXISTS (SELECT FROM rolewatch_index.openings o WHERE o.id=p.opening_id AND o.state='open');
                            INSERT INTO rolewatch_index.open_postings (opening_id,version_id,embedding_key,code)
                            SELECT o.id,v.id,v.embedding_key,rolewatch_index.embedding_code(e.embedding)
                            FROM rolewatch_index.openings o
                            JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
                            LEFT JOIN rolewatch_index.embeddings e ON e.text_digest=v.embedding_key
                            WHERE o.id=NEW.id AND o.state='open'
                            ON CONFLICT (opening_id) DO UPDATE
                                SET version_id=EXCLUDED.version_id,embedding_key=EXCLUDED.embedding_key,code=EXCLUDED.code;
                            RETURN NULL;
                        END $$;
                    ANALYZE rolewatch_index.openings,rolewatch_index.posting_presence,rolewatch_index.open_postings,
                        rolewatch_index.location_keys,rolewatch_index.read_demand""")


def _digest_bytes(conn, _version):
    _rewrite_settings(conn)
    conn.execute("""ALTER TABLE rolewatch_index.saved_facts
                        -- Reads set aside by hand carry a suffix no digest has.
                        ALTER step_digest TYPE bytea USING CASE WHEN length(step_digest)=64 THEN decode(step_digest,'hex')
                            ELSE sha256(convert_to(step_digest,'UTF8')) END,
                        ALTER read_digest TYPE bytea USING decode(read_digest,'hex'),
                        ALTER reading_digest TYPE bytea USING decode(reading_digest,'hex');
                    ALTER TABLE rolewatch_index.embeddings ALTER text_digest TYPE bytea USING decode(text_digest,'hex');
                    ANALYZE rolewatch_index.saved_facts,rolewatch_index.embeddings""")


def _seen_through(conn, _version):
    conn.execute("ALTER TABLE rolewatch_index.sources ADD COLUMN seen_through timestamptz")


def _drop_retired_search_indexes(conn, _version):
    # Older backups can still hold these indexes. The places index can reject long lists when dedup signs an opening.
    conn.execute("""DROP INDEX IF EXISTS rolewatch_index.openings_role_places,
                    rolewatch_index.embeddings_ann_2c3e65913803,
                    rolewatch_index.posting_versions_embedding_key""")


def _undated_texts(conn, _version):
    _rewrite_settings(conn)
    undated = []
    with conn.cursor(name="texts", row_factory=dict_row) as texts:
        texts.execute("""SELECT digest,body FROM rolewatch_index.texts t
                         WHERE EXISTS (SELECT FROM jobs j WHERE j.description_digest=t.digest)""")
        while rows := texts.fetchmany(VERSIONS_PER_COPY):
            for row, text in zip(rows, index_text.decode_all(conn, [row["body"] for row in rows]), strict=True):
                if digest := undated_digest(text):
                    undated.append((row["digest"], digest))
    # The column comes last, so its lock on jobs lasts only as long as the update.
    conn.execute("ALTER TABLE jobs ADD COLUMN undated_digest bytea")
    conn.execute("""UPDATE jobs j SET undated_digest=u.undated
                    FROM unnest(%s::bytea[],%s::bytea[]) AS u(digest,undated) WHERE j.description_digest=u.digest""",
                 ([digest for digest, _ in undated], [digest for _, digest in undated]))
    # The job page finds an ad's other copies by this value (queues.AD_TEXT).
    conn.execute("""CREATE INDEX jobs_ad_text ON jobs
                    ((CASE WHEN undated_digest IS NULL THEN description_digest ELSE undated_digest END))""")


def _awaiting_model(conn, _version):
    conn.execute("""CREATE INDEX dedup_decisions_awaiting_model ON rolewatch_index.dedup_decisions (opening_id)
                    WHERE method='awaiting_model'""")


# These two serve the screened-out count (queues.SCREENED_OUT_COUNT). Each locks one table: a request can hold a job
# while it waits to save its assessment.
def _excluding_assessments(conn, _version):
    conn.execute("SET LOCAL statement_timeout = '10min'")
    conn.execute("""CREATE INDEX assessments_excluding ON assessments (workspace_id,version) INCLUDE (state)
                        WHERE state<>'complete' OR result->>'outcome'='excluded' OR result->>'location_scope'='excluded'""")


def _live_jobs(conn, _version):
    conn.execute("SET LOCAL statement_timeout = '10min'")
    # The column comes after the long read, so its lock on jobs is short, and defaults to the state most jobs have, so
    # few rows are written.
    conn.execute("""CREATE TEMP TABLE closed_jobs ON COMMIT DROP AS
                        SELECT j.workspace_id,j.id FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id
                        WHERE o.state<>'open';
                    ALTER TABLE jobs ADD COLUMN live boolean NOT NULL DEFAULT true;
                    UPDATE jobs j SET live=false FROM closed_jobs c WHERE (j.workspace_id,j.id)=(c.workspace_id,c.id);
                    CREATE INDEX jobs_undecided ON jobs (workspace_id)
                        INCLUDE (current_version,previous_assessment_version,opening_id,ranked,status,employer_key)
                        WHERE live AND status='Not applied yet' AND restore_override IS NULL""")


MIGRATIONS = ((BASELINE, _install_baseline), (79, _discovery_cycles), (80, _indexed_queue), (81, _drop_unused),
              (82, _title_similarity), (83, _drop_review_state), (84, _retire_old_jobs), (85, _opening_work),
              (86, _drop_invitations), (87, _location_key_lists), (88, _open_postings), (89, _one_job_per_opening),
              (90, _output_versioned_facts), (91, _drop_revisions), (92, _seen_jobs), (93, _posting_codes),
              (94, _packed_versions), (95, _numbered_versions), (96, _digest_bytes),
              (97, _seen_through), (98, _drop_retired_search_indexes), (99, _undated_texts),
              (100, _awaiting_model), (101, _excluding_assessments), (102, _live_jobs))
SCHEMA_POLL_SECONDS = 2
# Railway gives the API's pre-deploy migration 1,200 seconds (preDeployTimeoutSeconds). It waits this long for the old
# worker to drain (RAILWAY_DEPLOYMENT_DRAINING_SECONDS, 120) and for the worker's build if it lags the API's.
MIGRATION_DRAIN_SECONDS = 600


def _schema_version(conn) -> int:
    if not conn.execute(
        "SELECT to_regclass('rolewatch_control.schema_migrations') AS ledger"
    ).fetchone()["ledger"]:
        return 0
    return conn.execute(
        "SELECT COALESCE(max(version), 0) AS version FROM rolewatch_control.schema_migrations"
    ).fetchone()["version"]


def _check_workspace_mode(conn, *, local: bool) -> bool:
    row = conn.execute("""
        SELECT EXISTS (SELECT FROM rolewatch_control.workspaces WHERE id=%(local_id)s) AS has_local,
               EXISTS (SELECT FROM rolewatch_control.workspaces WHERE id NOT IN (%(local_id)s,%(index_id)s)) AS has_hosted
    """, {"local_id": LOCAL_WORKSPACE_ID, "index_id": INDEX_WORKSPACE_ID}).fetchone()
    if local and row["has_hosted"]:
        raise RuntimeError("Use a separate database for local Rolewatch. This database contains WorkOS workspaces.")
    if not local and row["has_local"]:
        raise RuntimeError("Use a separate database for WorkOS. This database contains the local workspace.")
    return row["has_local"]


def require_database_schema(*, local: bool, wait_seconds: float = 0):
    """Refuse to start on a different schema. With wait_seconds, a database that is only behind (the release's
    migration is still running as the API's pre-deploy command) is polled until it catches up."""
    deadline = monotonic() + wait_seconds
    while True:
        with db(control=True) as conn:
            version = _schema_version(conn)
            if version == MIGRATIONS[-1][0]:
                has_local = _check_workspace_mode(conn, local=local)
                if local and not has_local:
                    raise RuntimeError("Local workspace is missing. Run python -m rolewatch.pilot migrate.")
                return
        if version > MIGRATIONS[-1][0] or monotonic() >= deadline:
            raise RuntimeError("Rolewatch database needs an upgrade. Run python -m rolewatch.pilot migrate.")
        sleep(SCHEMA_POLL_SECONDS)


def migrate(*, provision_local: bool = False) -> int:
    """Apply the pending migrations, each in its own transaction, so the space one frees is there for the next and a run
    cut short resumes. They wait for the worker slot first: a deploy starts the new worker, which waits for this schema
    before it takes the slot, so the slot's holder is the old worker, draining, and no migration runs beside a worker
    built for the schema before it."""
    deadline, applied = monotonic() + MIGRATION_DRAIN_SECONDS, 0
    while True:
        with db(control=True) as conn:
            conn.execute("SET LOCAL lock_timeout = '5s'")
            conn.execute("SET LOCAL statement_timeout = '60s'")
            conn.execute(SCHEMA_LOCK)
            version = _schema_version(conn)
            if version > MIGRATIONS[-1][0]:
                raise RuntimeError("Rolewatch database schema requires a newer Rolewatch release.")
            pending = [(number, migration) for number, migration in MIGRATIONS if number > version]
            if not pending or conn.execute(
                    "SELECT pg_try_advisory_xact_lock(%s) AS slot", (WORKER_SLOT_LOCK,)).fetchone()["slot"]:
                for number, migration in pending[:1]:
                    migration(conn, version)
                    conn.execute("INSERT INTO rolewatch_control.schema_migrations (version) VALUES (%s)", (number,))
                    applied += 1
                has_local = _check_workspace_mode(conn, local=provision_local)
                if len(pending) > 1:
                    continue
                if provision_local and not has_local:
                    conn.execute("INSERT INTO rolewatch_control.workspaces (id, auth_subject) VALUES (%s, %s)",
                                 (LOCAL_WORKSPACE_ID, LOCAL_SUBJECT))
                    initialize_workspace(conn, LOCAL_WORKSPACE_ID)
                return applied
        if monotonic() >= deadline:
            raise RuntimeError("A worker still holds the worker slot, so the migration did not run. Stop the old worker "
                               "and run python -m rolewatch.pilot migrate again.")
        sleep(WORKER_SLOT_POLL_SECONDS)
