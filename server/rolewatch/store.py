"""Postgres persistence for sources, posting versions, and user actions."""
import json
import os
import re
import subprocess
import sys
from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .boards import (FEEDS, ats_lead, url_identity_key, workday)
from .boards.feeds import workable_shortlink_path
from .config import INDEX_WORKSPACE_ID, LOCAL_SUBJECT, LOCAL_WORKSPACE_ID, RESULT_SALT, open_signup_cap
from .criteria import criteria_from, search_setup_error
from . import content_hash, index_version
from . import index_text
from .posting_facts import PostingFacts
from .queues import PROFILE_DIGEST, SCREENING_INPUT, SCREENING_TEXT
from .employer_names import employer_key
from .text import text_key

DEFAULT_DB_URL = "postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch"
# Bump when the completed assessment needs to change.
POLICY = "2026-12-preference-rank"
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
# A job no person acted on.
UNTOUCHED = """j.status='Not applied yet' AND j.next_action IS NULL AND j.restore_override IS NULL
    AND NOT EXISTS (SELECT FROM application_events e WHERE (e.workspace_id,e.job_id)=(j.workspace_id,j.id))
    AND NOT EXISTS (SELECT FROM decision_feedback d WHERE (d.workspace_id,d.job_id)=(j.workspace_id,j.id))
    AND NOT EXISTS (SELECT FROM application_skill_analysis s WHERE (s.workspace_id,s.job_id)=(j.workspace_id,j.id))
    AND NOT EXISTS (SELECT FROM assessments a WHERE (a.workspace_id,a.job_id)=(j.workspace_id,j.id)
                    AND a.result->>'reviewed_by_user'='true')"""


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
        SELECT DISTINCT opening_id FROM jobs WHERE opening_id IS NOT NULL GROUP BY workspace_id,opening_id HAVING count(*)>1""")])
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


def _cards_from_board_facts(conn, _version):
    # The fill reads for some seconds, so it goes before the changes that lock the facts.
    conn.execute("""-- A new card takes its work mode from the board facts (card_workplace). Fill the undecided jobs
                    -- whose board states one the adapter missed.
                    UPDATE jobs j SET posting=j.posting || jsonb_build_object('workplace',b.mode)
                    FROM (SELECT f.version,stated.mode FROM rolewatch_index.version_board_facts f CROSS JOIN LATERAL (
                              SELECT min(mode#>>'{}') AS mode
                              FROM jsonb_path_query(f.facts,'$.work_options.claims[*].value.mode ? (@ != null)') mode
                              HAVING count(DISTINCT mode)=1) stated) b
                    WHERE b.version=j.posting->>'index_board_version'
                      AND j.status='Not applied yet' AND j.posting->>'workplace' IS NULL;
                    ALTER TABLE rolewatch_index.version_board_facts DROP COLUMN revision;
                    ALTER TABLE rolewatch_index.location_key_lists DROP COLUMN revision""")


MIGRATIONS = ((BASELINE, _install_baseline), (79, _discovery_cycles), (80, _indexed_queue), (81, _drop_unused),
              (82, _title_similarity), (83, _drop_review_state), (84, _retire_old_jobs), (85, _opening_work),
              (86, _drop_invitations), (87, _location_key_lists), (88, _open_postings), (89, _one_job_per_opening),
              (90, _output_versioned_facts), (91, _cards_from_board_facts))
SCHEMA_LOCK = "SELECT pg_advisory_xact_lock(111916)"
SCHEMA_POLL_SECONDS = 2
FACT_READ_LOCK = 111931
# One worker at a time holds this for its whole life. A deploy starts the new worker while the old one drains, and two
# worker pools do not fit the database's connection limit, so the new one waits here until the old exits.
WORKER_SLOT_LOCK = 111944
# A process that claims work holds this lock, keyed by its owner ID, for its whole life (own_work). A claim's owner is
# alive exactly while the lock is held: a process that dies loses its session and so its lock, and a live one keeps
# its claims however long a pause, a busy pool or a slow write lasts. Claims need no lease to renew.
WORK_OWNER_LOCK = 111945
WORKER_SLOT_POLL_SECONDS = 2
# Railway gives the API's pre-deploy migration 1,200 seconds (preDeployTimeoutSeconds). It waits this long for the old
# worker to drain (RAILWAY_DEPLOYMENT_DRAINING_SECONDS, 120) and for the worker's build if it lags the API's.
MIGRATION_DRAIN_SECONDS = 600
API_POOL_SIZE = 8
# A database that is out of connections frees some within seconds, as a deploy's old containers finish. Starting
# processes wait for one this long instead of crashing, which a deploy would count as a failed release.
CONNECT_RETRY_SECONDS = 60
INTERVIEW_STAGES = ("Interviewing", "Technical interview", "Final interview")
APPLICATION_STAGES = ("Submitted", "Recruiter screen", *INTERVIEW_STAGES, "Offer")
UNKNOWN_APPLICATION_STAGE = "Stage unknown"
CLOSED_APPLICATION_STATUSES = ("Rejected", "Declined")
APPLIED_STATUSES = (*APPLICATION_STAGES, *CLOSED_APPLICATION_STATUSES)
REQUESTED_SEARCH = "({run}.kind='search' AND {run}.scheduled_for IS NULL) IS TRUE"
RETRYABLE_ASSESSMENT_STATES = ("error", "superseded", "cancelled")
MAX_ASSESSMENT_ATTEMPTS = 3
STATUSES = (
    "Not applied yet", "Decided not to apply", *APPLIED_STATUSES, UNKNOWN_APPLICATION_STAGE,
)
# Bound what a single workspace can send the model: the profile travels with every
# assessment, and each re-screen replays it across the whole inbox. ~256 KB is roughly
# eight times a large résumé-derived profile. shortcut: generous char bound, tighten if
# legitimate profiles approach it.
MAX_PROFILE_BYTES = 256 * 1024

# Undo follows the previous decision for the job. Remove both status transitions in each pair.
UNDONE_DECISION_EVENTS = """
    SELECT u.job_id, undone.id
    FROM decision_feedback u
    JOIN LATERAL (
        SELECT event_id FROM decision_feedback WHERE job_id=u.job_id AND id<u.id ORDER BY id DESC LIMIT 1
    ) target ON true
    CROSS JOIN LATERAL (VALUES (u.event_id), (target.event_id)) undone(id)
    WHERE u.action='undo' AND u.source IN ('review','skipped') AND undone.id IS NOT NULL
"""

_workspace = ContextVar[UUID | None]("rolewatch_workspace", default=None)
_pool = ContextVar[ConnectionPool | None]("rolewatch_pool", default=None)
_run_claim = ContextVar[UUID | None]("rolewatch_run_claim", default=None)
_worker_stopping = ContextVar[Event | None]("rolewatch_worker_stopping", default=None)


class ProfileTooLarge(ValueError):
    """The submitted profile exceeds the per-workspace storage and model-input bound."""


class WorkspaceNotFound(LookupError):
    """The authenticated account has no usable workspace."""


class WorkspaceBlocked(RuntimeError):
    """Pilot access was suspended by an admin."""

    work_deferred = True

    def __init__(self):
        super().__init__("This workspace is blocked.")


class SignupCapacityReached(RuntimeError):
    """The open pilot has reached its workspace cap."""


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", DEFAULT_DB_URL)
    options = conninfo_to_dict(url).get("options", os.environ.get("PGOPTIONS", ""))
    # Compilation can dominate execution time for short queries with high estimated costs.
    # A process killed mid-transaction can leave its session open. The idle timeout releases an idle session's locks,
    # and the TCP timeout ends a session left writing results to a client that is gone. Parallel workers share
    # the host's small /dev/shm, and large index scans exhausted it ("could not resize shared memory segment").
    # Keepalives let the server drop an idle session whose container is gone: orphans filled all 100 slots at 18:15 UTC.
    # The connection check cancels a running query whose container is gone: eight orphaned scans ran for hours and
    # left 5 GB of temporary files on the database volume.
    return make_conninfo(url, options=f"{options} -c jit=off -c idle_in_transaction_session_timeout=10min "
                                      "-c tcp_user_timeout=60s -c client_connection_check_interval=10s "
                                      "-c max_parallel_workers_per_gather=0 "
                                      "-c tcp_keepalives_idle=60 -c tcp_keepalives_interval=10 -c tcp_keepalives_count=3".strip())


def current_conninfo() -> str:
    """The database the bound pool serves, else the configured one: for a session that cannot come from the pool."""
    pool = _pool.get()
    return pool.conninfo if pool is not None else database_url()


def connect(conninfo=None, **kwargs):
    """A session of its own, waiting up to CONNECT_RETRY_SECONDS while the database has no free connection."""
    deadline = monotonic() + CONNECT_RETRY_SECONDS
    while True:
        try:
            return psycopg.connect(database_url() if conninfo is None else conninfo, **kwargs)
        except psycopg.OperationalError as exc:
            # A refused connection carries no SQLSTATE, only the server's message. A role without the superuser
            # attribute is refused earlier, once only the reserved slots are left.
            if not any(full in str(exc) for full in ("too many clients", "remaining connection slots are reserved")) \
                    or monotonic() >= deadline:
                raise
            sleep(1)


@contextmanager
def worker_slot():
    """Hold the worker slot for the process's life, waiting while a worker that a deploy replaces drains, and own the
    worker's claims on the same session. Returns the owner ID, or None without the slot when this process is asked to
    stop first, as a newer deploy replaces it before it starts."""
    with connect(autocommit=True) as conn:
        while not conn.execute("SELECT pg_try_advisory_lock(%s)", (WORKER_SLOT_LOCK,)).fetchone()[0]:
            if worker_draining():
                yield None
                return
            sleep(WORKER_SLOT_POLL_SECONDS)
        yield _own(conn)


@contextmanager
def own_work():
    """Own claims for the life of the block on a session of its own, and return the owner ID they record."""
    with connect(current_conninfo(), autocommit=True) as conn:
        yield _own(conn)


def _own(conn):
    """Take a new owner ID's lock on the session for its life. Recovery requeues the claims of an owner whose lock no
    session holds."""
    owner = uuid4()
    conn.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (WORK_OWNER_LOCK, str(owner)))
    return owner


def owner_gone(column: str) -> str:
    """SQL true when no session holds the owner lock of the ID in `column`, so its claims belong to no live process."""
    return f"""NOT EXISTS (SELECT FROM pg_locks l WHERE l.locktype='advisory' AND l.granted AND l.objsubid=2
        AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND l.classid={WORK_OWNER_LOCK} AND l.objid=hashtext({column}::text)::oid)"""


def connection_pool(*, max_size=API_POOL_SIZE, conninfo=None):
    return ConnectionPool(conninfo if conninfo is not None else database_url(), kwargs={"row_factory": dict_row},
                          min_size=1, max_size=max_size, timeout=5, open=False)


@contextmanager
def bind_run_claim(claim_id: UUID):
    token = _run_claim.set(claim_id)
    try:
        yield
    finally:
        _run_claim.reset(token)


@contextmanager
def bind_connection_pool(pool: ConnectionPool | None):
    token = _pool.set(pool)
    try:
        yield
    finally:
        _pool.reset(token)


@contextmanager
def stop_worker_work_on_exit():
    stopping = Event()
    token = _worker_stopping.set(stopping)
    try:
        yield stopping.set
    finally:
        stopping.set()
        _worker_stopping.reset(token)


# Set when the platform asks the worker process to stop, as a deploy replaces it. Work the worker can save is saved
# before the process exits, as crawls do with the reads in flight.
_worker_draining = Event()


def drain_worker(*_):
    _worker_draining.set()


def worker_draining():
    """Whether the worker is ending: a deploy asked it to stop, or a failure is stopping its work."""
    return _worker_draining.is_set() or worker_stopping()


def worker_stopping():
    return (stopping := _worker_stopping.get()) is not None and stopping.is_set()


def check_worker_stopping():
    if worker_stopping():
        raise CancelledError


def run_apart(module, *args):
    """Run a module's `main` in a process of its own and return its exit code. CPU-bound Python inside the worker shares
    one interpreter lock with the crawl and screening, and runs 10 to 20 times slower than alone. A stopping worker
    stops the process, so it never outlives the worker's drain."""
    child = subprocess.Popen([sys.executable, "-m", module, *map(str, args)], cwd=Path(__file__).parent.parent)
    try:
        while child.poll() is None:
            check_worker_stopping()
            with suppress(subprocess.TimeoutExpired):
                child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait()
    if child.returncode:
        check_worker_stopping()  # A child that failed as the worker stops, a download cut short say, is a stop.
    return child.returncode


@contextmanager
def db(*, control: bool = False, read_snapshot: bool = False):
    workspace_id = None if control else _workspace.get()
    if not control and workspace_id is None:
        raise WorkspaceNotFound("A workspace is required for this database transaction.")
    pool = _pool.get()
    connection = pool.connection() if pool is not None else connect(row_factory=dict_row)
    with connection as conn:
        if read_snapshot:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if workspace_id is not None:
            conn.execute("SET LOCAL ROLE rolewatch_workspace")
            conn.execute("SELECT set_config('rolewatch.workspace_id', %s, true)", (str(workspace_id),))
        yield conn


def workspace_id_for_subject(auth_subject: str) -> UUID | None:
    with db(control=True) as conn:
        row = conn.execute("SELECT id,blocked_at FROM rolewatch_control.workspaces WHERE auth_subject=%s",
                           (auth_subject,)).fetchone()
        if row is None:
            return None
        if row["blocked_at"] is not None:
            raise WorkspaceBlocked
        return row["id"]


def saved_posting_facts(step_digest: str, read_digest: str) -> PostingFacts | None:
    """The facts a step saved for what it read, or None when none match both digests or the saved JSON no longer fits."""
    with db(control=True) as conn:
        row = conn.execute("SELECT facts FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                           (step_digest, read_digest)).fetchone()
    return None if row is None else index_version.saved_facts(row["facts"])


@contextmanager
def session_lock(key: str, params=(), *, wait=True):
    """Hold the advisory lock the SQL expression `key` names for the block, on a pooled session outside any
    transaction, so a model call or a long import made meanwhile holds no transaction open. Returns whether the lock
    was taken, always after waiting for it with `wait`. The session stays out of the pool until the block ends."""
    pool = _pool.get()
    with pool.connection() if pool is not None else connect(row_factory=dict_row) as conn:
        conn.set_autocommit(True)
        try:
            locked = conn.execute(f"SELECT pg_{'' if wait else 'try_'}advisory_lock({key}) AS locked",
                                  params).fetchone()["locked"]
            try:
                yield wait or locked
            finally:
                if wait or locked:
                    try:
                        conn.execute(f"SELECT pg_advisory_unlock({key})", params)
                    except BaseException:
                        conn.close()  # The pool replaces a closed session, and closing it releases the lock.
                        raise
        finally:
            if not conn.closed:
                conn.set_autocommit(False)


def _read_claim(key: str):
    """Each assessment holds its claim's session while a cold read borrows a second, so a pool that screens needs
    two connections per assessment."""
    return session_lock("hashtextextended(%s, %s)", (key, FACT_READ_LOCK))


def claim_posting_facts(step_digest: str, read_digest: str):
    """Hold one fact read for its duration, so concurrent assessments of the same posting wait for it."""
    return _read_claim(f"{step_digest}:{read_digest}")


ON_CONFLICT = {
    True: "UPDATE SET facts=EXCLUDED.facts, reading_digest=EXCLUDED.reading_digest, reading=EXCLUDED.reading, "
          "saved_at=now()",
    False: "NOTHING",
}


def save_posting_facts(step_digest: str, read_digest: str, facts: PostingFacts,
                       reading: tuple[str, dict] | None = None, *, conn=None, replace=True) -> None:
    """Save the facts under both digests, for every workspace and the job index, with the reading digest and model
    reading they were grounded from when the step keeps it. A later save replaces the earlier one, except a save that
    carries an earlier read, which passes `replace=False`."""
    reading_digest, reply = reading if reading and reading[1] is not None else (None, None)
    payload = facts.model_dump(mode="json", exclude_defaults=True, exclude_computed_fields=True)
    with (db(control=True) if conn is None else nullcontext(conn)) as conn:
        conn.execute(f"""INSERT INTO rolewatch_index.saved_facts (step_digest, read_digest, facts, reading_digest, reading)
                         VALUES (%s,%s,%s,%s,%s) ON CONFLICT (step_digest, read_digest) DO {ON_CONFLICT[replace]}""",
                     (step_digest, read_digest, Jsonb(payload), reading_digest, None if reply is None else Jsonb(reply)))


def claim_screening_reply(step_digest: str, input_digest: str):
    """Only one assessment buys an exact reply for the bound workspace at a time."""
    return _read_claim(f"screening:{current_workspace_id()}:{step_digest}:{input_digest}")


def saved_reply(step_digest: str, input_digest: str) -> dict | None:
    """The bound workspace's saved model reply to this exact input, marked used."""
    with db() as conn:
        row = conn.execute("""UPDATE screening_replies SET used_at=now() WHERE step_digest=%s AND input_digest=%s
                              RETURNING reply""", (step_digest, input_digest)).fetchone()
    return None if row is None else row["reply"]


def save_reply(step_digest: str, input_digest: str, reply: dict) -> None:
    with db() as conn:
        conn.execute("""INSERT INTO screening_replies (step_digest, input_digest, reply) VALUES (%s,%s,%s)
                        ON CONFLICT (workspace_id, step_digest, input_digest)
                        DO UPDATE SET reply=EXCLUDED.reply, used_at=now()""", (step_digest, input_digest, Jsonb(reply)))


def saved_employer_pages(page_key: str, since: datetime) -> tuple[dict, ...] | None:
    """The pages an employer search saved since the freshness cutoff."""
    with db(control=True) as conn:
        row = conn.execute("""SELECT pages FROM rolewatch_index.employer_pages
                               WHERE page_key=%s AND saved_at >= %s""",
                           (page_key, since)).fetchone()
    return None if row is None else tuple(row["pages"])


def save_employer_pages(page_key: str, pages: tuple[dict, ...]) -> None:
    """Save the pages for every workspace. A later save replaces the earlier one."""
    with db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.employer_pages (page_key, pages, saved_at)
                        VALUES (%s,%s,clock_timestamp())
                        ON CONFLICT (page_key) DO UPDATE SET pages=EXCLUDED.pages, saved_at=EXCLUDED.saved_at""",
                     (page_key, Jsonb(list(pages))))


@contextmanager
def bind_workspace(workspace_id: UUID):
    token = _workspace.set(workspace_id)
    try:
        yield
    finally:
        _workspace.reset(token)


def occupied_seats(conn) -> int:
    # Blocked workspaces release their seat so an admin can reclaim capacity from abuse.
    return conn.execute(
        "SELECT count(*) AS total FROM rolewatch_control.workspaces WHERE blocked_at IS NULL AND id<>%s",
        (INDEX_WORKSPACE_ID,),
    ).fetchone()["total"]


def _pilot_at_capacity(conn, cap: int | None) -> bool:
    return cap is not None and occupied_seats(conn) >= cap


def provision_workspace(auth_subject: str, email: str) -> tuple[UUID, bool]:
    """Create a pilot workspace for a verified account if a seat is free."""
    if not auth_subject.strip():
        raise ValueError("An authenticated subject is required")
    with db(control=True) as conn:
        conn.execute(SCHEMA_LOCK)
        existing = conn.execute("SELECT id,blocked_at FROM rolewatch_control.workspaces WHERE auth_subject=%s",
                                (auth_subject,)).fetchone()
        if existing:
            if existing["blocked_at"] is not None:
                raise WorkspaceBlocked
            return existing["id"], False
        cap = open_signup_cap()
        if _pilot_at_capacity(conn, cap):
            raise SignupCapacityReached
        workspace_id = uuid4()
        conn.execute("INSERT INTO rolewatch_control.workspaces (id, auth_subject, email) VALUES (%s,%s,%s)",
                     (workspace_id, auth_subject, email))
        _initialize_workspace(conn, workspace_id)
        return workspace_id, True


def current_workspace_id() -> UUID | None:
    return _workspace.get()


def record_workspace_activity(workspace_id: UUID, email: str | None, locale: str | None = None):
    with db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_control.workspaces
            SET last_activity_at=now(),email=COALESCE(%s,email),locale=COALESCE(%s,locale) WHERE id=%s""",
                     (email, locale, workspace_id))


def posting_id(posting: dict) -> str:
    return content_hash.digest(posting["key"])[:24]


def identity_keys(posting):
    """Strong opening aliases: the exact requisition and the normalized application link."""
    company = text_key(posting.get("company"))
    title = text_key(posting.get("title"))
    keys = set()
    kind = posting.get("key", "").partition(":")[0]
    for field in ("url", "application_url"):
        url = posting.get(field)
        # A feed ad's employer link can change to another requisition, so it joins the employer's posting only
        # through the publisher lookup (index_store._linked_opening), never as an alias that could merge two openings.
        if not url or field == "application_url" and kind in FEEDS:
            continue
        lead = ats_lead(url)
        try:
            parts = urlsplit(url)
            path = parts.path.rstrip("/")
            shortlink = workable_shortlink_path(parts)
            # Employer pages may link every opening to the same application form.
            if kind == "web" and field == "application_url" and not (lead or shortlink):
                continue
            uuid_path = path.removesuffix("/application").rstrip("/")
            uuid = re.search(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", uuid_path, re.I)
            if uuid and company and title:
                keys.add("uuid:" + content_hash.digest([uuid.group(1).lower(), company, title]))
        except ValueError:
            continue
        if lead:
            keys.add(url_identity_key(url))
            continue
        try:
            host = parts.hostname or ""
            query = sorted((name, value) for name, value in parse_qsl(parts.query)
                           if not name.lower().startswith("utm_") and name.lower() not in ("ref", "source", "trk"))
        except ValueError:
            continue
        if parts.scheme == "https" and host and parts.path not in ("", "/"):
            # A prior sighting may retain either alias after the board stops returning the link.
            paths = (shortlink, shortlink + "/apply") if shortlink else (path,)
            keys.update("url:" + content_hash.digest([host, path, query, company, title]) for path in paths)
    return sorted(keys)



def review_fingerprint(posting, facts, pay):
    """Find equivalent ads for review while retaining each requisition."""
    lead = ats_lead(posting.get("url"))
    if not lead:
        return None
    board, _ = lead
    raw = posting["raw"] if isinstance(posting.get("raw"), dict) else {}
    description = " ".join((posting.get("description") or "").split())
    if len(description) < 180 or len(set(description.split())) < 25:
        return None
    body_key = content_hash.digest(description.casefold())
    title = re.findall(r"[\w+#]+", (posting.get("title") or "").casefold())
    company = text_key(posting.get("company"))
    if not company or not title:
        return None
    categories = raw["categories"] if isinstance(raw.get("categories"), dict) else {}
    hiring_areas = sorted({content_hash.digest(claim.value.hiring_area) for claim in facts.work_options.claims
                           if claim.value.hiring_area})
    terms_key = content_hash.digest([
        board["url"], company, title,
        raw.get("department") or categories.get("department"), raw.get("team") or categories.get("team"),
        # The empty slot held a pay cap. It keeps the fingerprints saved before it went.
        sorted({claim.value for claim in facts.employment_types.claims}) or None, pay, None,
        hiring_areas,
    ])
    return f"{terms_key}:{body_key}"


# An account the person has not used for this long is matched, screened and maintained again only once they come back.
# What it had queued waits. The local workspace records no activity and is always active.
ACTIVE_DAYS = 3
ACTIVE_WORKSPACE = f"""(w.blocked_at IS NULL AND (w.last_activity_at IS NULL
    OR w.last_activity_at>now()-interval '{ACTIVE_DAYS} days'))"""
# Source discovery finds employers for everyone, so it keeps the searches of people away for a few days.
DISCOVERY_ACTIVE_DAYS = 14


def refresh_due_workspaces(conn, refreshed_at) -> dict:
    """Active accounts with a search brief that still need this refresh, or whose person came back while its search
    still waits. Each has whether the person has been in the app since the refresh. Needs control access."""
    # Keep one scheduled run per refresh. An older run
    # can cover a newer refresh while it collects or once it has matched the index.
    rows = conn.execute(f"""
        SELECT p.workspace_id,p.data->'criteria' AS criteria,visited
        FROM profile p JOIN rolewatch_control.workspaces w ON w.id=p.workspace_id
        CROSS JOIN LATERAL (SELECT (w.last_activity_at>%(refreshed)s) IS TRUE AS visited) v
        WHERE {ACTIVE_WORKSPACE} AND w.id<>%(index)s
          AND NOT EXISTS (SELECT FROM runs r WHERE r.workspace_id=p.workspace_id AND r.kind='search'
                          AND NOT (visited AND r.scheduled_for IS NOT NULL
                                   AND r.state='queued' AND r.collection_started_at IS NULL)
                          AND (COALESCE(r.scheduled_for,r.created_at)>=%(refreshed)s
                               OR (r.state='queued' AND r.collection_started_at IS NULL)
                               OR (r.collection_started_at>=%(refreshed)s AND (
                                   r.state IN ('queued','running') OR EXISTS (
                                       SELECT FROM run_steps s WHERE (s.workspace_id,s.run_id)=(r.workspace_id,r.id)
                                       AND s.step_id='index_match' AND s.state IN ('ok','partial') AND s.error IS NULL)))))
        ORDER BY p.workspace_id
    """, {"index": INDEX_WORKSPACE_ID, "refreshed": refreshed_at}).fetchall()
    return {row["workspace_id"]: row["visited"] for row in rows
            if not search_setup_error(criteria_from({"criteria": row["criteria"] or {}}))}


def active_discovery_criteria(conn):
    """Read saved search preferences for active workspaces. Needs control access."""
    rows = conn.execute("""
        SELECT p.data->'criteria' AS criteria
        FROM profile p JOIN rolewatch_control.workspaces w ON w.id=p.workspace_id
        WHERE w.blocked_at IS NULL AND w.id<>%(index)s AND p.data ? 'criteria'
          AND (w.id=%(local)s OR w.last_activity_at>now()-make_interval(days=>%(active)s))
        ORDER BY w.id
    """, {"index": INDEX_WORKSPACE_ID, "local": LOCAL_WORKSPACE_ID, "active": DISCOVERY_ACTIVE_DAYS})
    criteria = (criteria_from({"criteria": row["criteria"] or {}}) for row in rows)
    return [brief for brief in criteria if not search_setup_error(brief)]


def saved_criteria(conn):
    saved = conn.execute("SELECT data->'criteria' AS criteria FROM profile").fetchone()["criteria"]
    return criteria_from({"criteria": saved or {}})


# The saved profile without the keys that only the app uses.
PROFILE_DATA = "SELECT data - 'onboarding_hidden' AS data FROM profile"


def profile_data(conn, *, lock=False) -> dict:
    return conn.execute(PROFILE_DATA + (" FOR UPDATE" if lock else "")).fetchone()["data"]


USEFUL_FINISHED_SEARCH = """r.finished_at IS NOT NULL
    AND (r.state='complete' OR (r.state='partial' AND EXISTS (
        SELECT FROM run_steps s WHERE (s.workspace_id,s.run_id)=(r.workspace_id,r.id) AND s.state IN ('ok','partial'))))"""
COMPLETED_SEARCH = f"EXISTS (SELECT FROM runs r WHERE r.kind='search' AND {USEFUL_FINISHED_SEARCH})"


def inbox_onboarding(conn):
    status = conn.execute(f"""
        SELECT COALESCE(data->'criteria', '{{}}') AS criteria,
               COALESCE(jsonb_array_length(data->'facts') > 0, false) AS has_evidence,
               {COMPLETED_SEARCH} AS search_completed, data @> '{{"onboarding_hidden":true}}' AS hidden
        FROM profile
    """).fetchone()
    status["brief_saved"] = search_setup_error(criteria_from({"criteria": status.pop("criteria")})) is None
    if status["brief_saved"] and status["has_evidence"] and status["search_completed"]:
        status["hidden"] = True
    return status


def profile_within_limit(data: dict) -> bool:
    return len(json.dumps(data, ensure_ascii=False).encode()) <= MAX_PROFILE_BYTES


def save_profile(conn, data: dict):
    if not profile_within_limit(data):
        raise ProfileTooLarge("Your profile is too large to save. Remove some experience or skill entries and try again.")
    # Keep dismissal, and remember completion if the user later removes their last profile fact.
    conn.execute(f"""
        UPDATE profile SET data=%s || CASE
            WHEN data @> '{{"onboarding_hidden":true}}'
              OR (NOT %s AND data ? 'criteria' AND jsonb_array_length(data->'facts') > 0 AND {COMPLETED_SEARCH})
            THEN '{{"onboarding_hidden":true}}'::jsonb
            ELSE '{{}}'::jsonb
        END
    """, (Jsonb(data), bool(data.get("facts"))))


def posting_employer_key(posting: dict) -> str:
    """The registry key of a posting's employer: the one an index posting carries, whatever name it shows."""
    return posting.get("employer_key") or employer_key(posting.get("company"))


def employer_keys(conn, name: str) -> list[str]:
    """The registry keys a typed or shown employer name stands for: its own key, and the key of each employer the
    registry shows by that name, such as a board's own name for its employer."""
    return sorted({employer_key(name), *(row["key"] for row in conn.execute(
        "SELECT key FROM rolewatch_index.employers WHERE lower(name)=lower(%s)", (name,)))} - {""})


def employer_blocked(conn, keys: list[str]) -> bool:
    return bool(conn.execute("SELECT 1 FROM employer_exclusions WHERE key=ANY(%s)", (keys,)).fetchone())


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
    """Apply the pending migrations. They wait for the worker slot first: a deploy starts the new worker, which waits
    for this schema before it takes the slot, so the slot's holder is the old worker, draining, and no migration runs
    beside a worker built for the schema before it."""
    deadline = monotonic() + MIGRATION_DRAIN_SECONDS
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
                for number, migration in pending:
                    migration(conn, version)
                    conn.execute("INSERT INTO rolewatch_control.schema_migrations (version) VALUES (%s)", (number,))
                    version = number
                has_local = _check_workspace_mode(conn, local=provision_local)
                if provision_local and not has_local:
                    conn.execute("INSERT INTO rolewatch_control.workspaces (id, auth_subject) VALUES (%s, %s)",
                                 (LOCAL_WORKSPACE_ID, LOCAL_SUBJECT))
                    _initialize_workspace(conn, LOCAL_WORKSPACE_ID)
                return len(pending)
        if monotonic() >= deadline:
            raise RuntimeError("A worker still holds the worker slot, so the migration did not run. Stop the old worker "
                               "and run python -m rolewatch.pilot migrate again.")
        sleep(WORKER_SLOT_POLL_SECONDS)


def _initialize_workspace(conn, workspace_id: UUID):
    conn.execute("INSERT INTO profile(workspace_id,data) VALUES (%s,%s)",
                 (workspace_id, Jsonb({"facts": [], "languages": []})))
    conn.execute("INSERT INTO inbox_revision(workspace_id) VALUES (%s)", (workspace_id,))


def enqueue_run(conn, kind: str, *, created_at: datetime | None = None):
    run_id = uuid4()
    conn.execute("""INSERT INTO runs(id,kind,created_at) VALUES (%s,%s,COALESCE(%s,now()))""",
                 (run_id, kind, created_at))
    return run_id


def workspace_blocked(conn, *, lock=False) -> bool:
    return conn.execute("SELECT blocked_at FROM rolewatch_control.workspaces WHERE id=%s" +
                        (" FOR KEY SHARE" if lock else ""), (current_workspace_id(),)).fetchone()["blocked_at"] is not None


def check_run_cancelled(conn, run_id, *, lock=False):
    check_worker_stopping()
    claim_id = _run_claim.get()
    if claim_id is not None and workspace_blocked(conn, lock=lock):
        raise WorkspaceBlocked
    # A key share lock makes cancellation and recovery, which lock the row for update, wait for this transaction.
    run = conn.execute("SELECT state,claim_id FROM runs WHERE id=%s" + (" FOR KEY SHARE" if lock else ""),
                       (run_id,)).fetchone()
    if claim_id is not None:
        if not run or run["state"] != "running" or run["claim_id"] != claim_id:
            raise CancelledError
    elif run and run["state"] == "cancelled":
        raise CancelledError


ASSESSMENT_POSTING_METADATA = {index_version.INDEX_BOARD_VERSION}


def assessment_posting_metadata(posting):
    # The Workday page check follows a specific source version, even when two listings have identical screening text.
    return set() if WORKDAY_PAGE in posting else ASSESSMENT_POSTING_METADATA


# Fields saved with a posting that screening never reads, a pay cap among them in inputs saved before December 2026.
# A change to one alone needs no new screening.
CARD_ONLY = {"countries", "url", "application_url", "workplace", "salary", "salary_cap"}


def screening_content(posting: dict, employer: str | None = None) -> dict:
    """The posting content a saved assessment answered. The employer counts by its registry key, which an assessment
    saves beside its input: the registry's better name for an employer, as `LinkedIn Job Wrapping` for
    `artefactlinkedin`, is no new content. Inputs saved before the key fall back to their company's key."""
    content = {key: value for key, value in posting.items()
               if key not in assessment_posting_metadata(posting) | CARD_ONLY}
    if "company" in content:
        content["company"] = employer or employer_key(content["company"])
    for key in ("location", "location_evidence"):
        if key in content:
            content[key] = sorted({text.strip() for text in content[key].split("|") if text.strip()})
    return content


def screening_profile(profile: dict) -> dict:
    criteria = criteria_from(profile)
    # Retain the null slot in the hash material used by existing assessments.
    criteria["salary_target"] = None
    # Keep the code-only pay period out of the snapshot and assessment version. Target levels stay: the rank step
    # reads them.
    del criteria["pay_period"]
    for field in ("titles", "skills", "avoid", "avoid_required_duties", "authorized", "employer_locations", "excluded_posting_languages", "employment_types",
                  "work_arrangements"):
        criteria[field] = sorted(criteria[field], key=str.casefold)
    saved = {key: value for key, value in profile.items() if key != "resume"}
    return {**saved, "criteria": criteria}


def assessment_version(posting, profile, policy):
    material = {key: value for key, value in posting.items() if key not in assessment_posting_metadata(posting)}
    return content_hash.digest([material, profile, policy, "model", RESULT_SALT])


def queue_assessment(conn, version, job_id, run_id, envelope, *, priority_requested=False):
    """Queue the assessment with references to the saved profile, the description's text, which the job it screens
    already names, and the index's board facts. It joins the queue where its run stands."""
    posting = envelope["posting"]
    description = posting.get("description")
    envelope = {**envelope, "posting": {key: value for key, value in posting.items()
                                         if key not in ("description", "board_facts")}}
    profile_digest = PROFILE_DIGEST.format("%(profile)s::jsonb")
    return conn.execute(
        f"""WITH profile AS (
               INSERT INTO screening_profiles(digest,profile) VALUES ({profile_digest},%(profile)s) ON CONFLICT DO NOTHING
           )
           INSERT INTO assessments(version,job_id,run_id,input,description_digest,priority_requested,recheck,queued_at)
           SELECT %(version)s,%(job_id)s,r.id,
                  %(envelope)s::jsonb || jsonb_build_object('profile_digest',{profile_digest}),%(description)s::bytea,
                  %(priority)s OR {REQUESTED_SEARCH.format(run='r')},
                  EXISTS (SELECT FROM assessments prior WHERE prior.job_id=%(job_id)s AND prior.version<>%(version)s
                            AND prior.result IS NOT NULL),
                  COALESCE(r.created_at,now())
           FROM (SELECT) queued LEFT JOIN runs r ON r.id=%(run_id)s
           ON CONFLICT (workspace_id,version) DO UPDATE SET state='queued',
               run_id=excluded.run_id,
               attempts=CASE WHEN assessments.state='superseded' THEN assessments.attempts ELSE 0 END,
               error=CASE WHEN assessments.state='superseded' THEN assessments.error END,
               retry_at=CASE WHEN assessments.state='superseded' THEN assessments.retry_at END,
               budget_deferred=(assessments.state='superseded' AND assessments.budget_deferred),
               input=COALESCE(assessments.input,excluded.input),description_digest=excluded.description_digest,
               priority_requested=excluded.priority_requested,recheck=excluded.recheck,queued_at=excluded.queued_at
           WHERE (assessments.state=ANY(%(retryable)s) OR ({WORKDAY_READY_RETRY}))
             AND (assessments.state<>'superseded' OR assessments.attempts<%(max_attempts)s) RETURNING version""",
        {"version": version, "job_id": job_id, "run_id": run_id, "profile": Jsonb(envelope["profile"]),
         "envelope": Jsonb({key: value for key, value in envelope.items() if key != "profile"}),
         "description": None if description is None else index_text.digest(description),
         "retryable": list(RETRYABLE_ASSESSMENT_STATES), "priority": priority_requested,
         "max_attempts": MAX_ASSESSMENT_ATTEMPTS, "page_ready": workday_page_ready(posting)},
    ).fetchone() is not None


def replace_assessment(conn, job_id, previous, version):
    """Switch the locked job to its desired check, revoke the old attempt and drop the inputs of the checks the job
    no longer names, in the same transaction. A later request for one of them reconstructs its input."""
    conn.execute("""
        UPDATE jobs j SET current_version=%s,previous_assessment_version=COALESCE((
            SELECT a.version FROM assessments a
            WHERE (a.workspace_id,a.version)=(j.workspace_id,j.current_version)
              AND a.result IS NOT NULL AND a.state='complete'
        ),j.previous_assessment_version)
        WHERE j.id=%s
    """, (version, job_id))
    supersede_assessment(conn, previous)
    conn.execute("""
        UPDATE assessments a SET input=NULL,description_digest=NULL FROM jobs j
        WHERE j.id=%s AND a.job_id=j.id AND a.input IS NOT NULL AND a.state IN ('cancelled','superseded')
          AND a.version<>j.current_version AND a.version IS DISTINCT FROM j.previous_assessment_version
    """, (job_id,))


def supersede_assessment(conn, version):
    conn.execute("""UPDATE assessments SET state='superseded',worker_id=NULL,claim_id=NULL
                    WHERE version=%s AND state IN ('queued','running')""", (version,))


def screening_inputs(conn, rows, key="input"):
    """Put the description back in each row's saved input, selected with SCREENING_INPUT and SCREENING_TEXT."""
    for row in rows:
        if (body := row.pop("description_body")) is not None:
            row[key]["posting"]["description"] = index_text.decode(conn, bytes(body))
    return rows


def board_kind(posting, lead):
    return lead[0]["kind"] if lead else posting["key"].split(":", 1)[0]


def with_board_facts(posting, *, conn=None):
    """A posting with the facts its board states in the index: at the version it names, or at the one listed now when
    the index dropped that. Raises LookupError when the index holds neither."""
    board = posting.get("board_facts")
    if board is None:
        columns = f"{index_version.BOARD_FACTS_COLUMNS},v.posting->>'key' AS source_key"
        params = {"version": posting.get(index_version.INDEX_BOARD_VERSION), "key": workday.native_key(posting)}
        row = conn.execute(index_version.workspace_version(columns, "%(version)s", "%(key)s"), params).fetchone()
        if row is None:
            raise LookupError(f"Index version {params['version']} of {posting['key']} not found")
        source_key = row["source_key"]
        if source_key and source_key.startswith("workday:") and source_key != posting["key"]:
            posting = {**posting, workday.SOURCE_POSTING_KEY: source_key}
        if row["board_version"] is None and workday.native_key(posting).startswith("workday:"):
            # Keep this snapshot identifiable as obsolete. Maintenance will rescreen the full current listing.
            return {**posting, "board_facts": PostingFacts().model_dump(mode="json")}
        board = index_version.board_facts_of(row)
        posting = {**posting, index_version.INDEX_BOARD_VERSION: row["board_version"]}
    return {**posting, "board_facts": PostingFacts.model_validate(board).model_dump(mode="json")}


def screening_posting(posting, *, conn=None):
    # Raw ATS representations include display markup and volatile fetch metadata. The employer key only finds the job's
    # employer, which its company already names.
    material = with_board_facts({key: value for key, value in posting.items()
                                 if key not in ("raw", "employer_key", WORKDAY_PAGE)}, conn=conn)
    version = material[index_version.INDEX_BOARD_VERSION]
    if conn is None or not workday.needs_detail(material, material["board_facts"]):
        return material
    row = conn.execute("""SELECT page->>'detail_digest' AS digest FROM rolewatch_index.workday_details
                           WHERE version=%s AND expires_at>now()""", (version,)).fetchone()
    return {**material, WORKDAY_PAGE: (row["digest"] if row else None) or "pending"}


# An unverified Workday listing starts pending. Its verified page contributes a digest when available.
WORKDAY_PAGE = "workday_page"
WORKDAY_READY_RETRY = """%(page_ready)s AND assessments.state='complete'
    AND assessments.result ? 'detail_pending'"""


def workday_page_ready(posting):
    return posting.get(WORKDAY_PAGE) not in (None, "pending", "unavailable")


def request_workday_pages(conn, versions):
    conn.execute("""INSERT INTO rolewatch_index.workday_details AS d(version)
                    SELECT DISTINCT version FROM unnest(%s::text[]) AS requested(version)
                    ON CONFLICT(version) DO UPDATE SET due_at=now(),failures=0,page=NULL,expires_at=DEFAULT
                    WHERE d.expires_at<=now()""", (versions,))


def screening_envelope(posting, profile, *, conn=None):
    return {"posting": screening_posting(posting, conn=conn), "profile": screening_profile(profile), "policy": POLICY}


# What a job keeps of its posting beside its own columns: what its card shows, with the work mode and pay
# version_posting reads from the facts. Its opening has the rest.
JOB_POSTING_FIELDS = ("key", index_version.INDEX_BOARD_VERSION, "location", "location_evidence", "application_url")
PAY_PERIODS = {"annual": "year", "monthly": "month", "weekly": "week", "daily": "day", "hourly": "hour"}


def _pay_label(pay):
    low, high = (value and f"{value.normalize():,f}" for value in (pay.minimum, pay.maximum))
    if low and high:
        amount = low if low == high else f"{low} – {high}"
    else:
        amount = f"Up to {high}" if high else f"From {low}"
    return (f"{pay.currency} {amount}" + (f" per {PAY_PERIODS[pay.period]}" if pay.period else "")
            + (f" ({', '.join(pay.market)})" if pay.market else ""))


def card_pay(posting, facts):
    """The pay a posting's card shows: the board's own words, else the amounts its facts state."""
    words = posting.get("salary")
    if words and words != "Not disclosed":
        return words
    return " | ".join(dict.fromkeys(_pay_label(claim.value) for claim in facts.pay.claims)) or None


def card_workplace(facts):
    """The work mode the board states, when it offers only one."""
    modes = {claim.value.mode for claim in facts.work_options.claims} - {None}
    return modes.pop() if len(modes) == 1 else None


JOB_TEXT = index_text.body_of("j.description_digest")
# The publish date a board payload states, kept on the job row: an index posting's payload stays with its version.
PUBLISHED_AT = "COALESCE(%(raw)s::jsonb->>'publishedAt', %(raw)s::jsonb->>'first_published')"
PUBLISHED = f"posting_published=COALESCE({PUBLISHED_AT},posting_published)"
JOB_CHANGED = """(posting IS DISTINCT FROM %(posting)s OR description_digest IS DISTINCT FROM %(description)s
    OR review_fingerprint IS DISTINCT FROM %(fingerprint)s)"""


def version_posting(conn, posting: dict, profile: dict, run_id) -> bool:  # noqa: C901
    """Insert one assessment per material version and profile/policy context."""
    facts = PostingFacts.model_validate(posting["board_facts"])
    pay = card_pay(posting, facts) or "Not disclosed"
    job_id = posting_id(posting)
    current = conn.execute("""SELECT current_version,status,url,posting->>'application_url' AS application_url,
                                     posting->>'index_board_version' AS index_board_version,
                                     review_fingerprint,previous_assessment_version
                              FROM jobs WHERE id=%s FOR UPDATE""", (job_id,)).fetchone()
    fingerprint = review_fingerprint(posting, facts, pay)
    employer = posting_employer_key(posting)
    if current and current["status"] != "Not applied yet":
        posting = posting | {"url": current["url"], "application_url": current["application_url"]}
    stored = ({key: posting[key] for key in JOB_POSTING_FIELDS if key in posting}
              | {"workplace": card_workplace(facts), "salary": pay})
    description, = index_text.save(conn, [posting["description"]])
    job = {"id": job_id, "title": posting["title"], "company": posting["company"], "employer": employer,
           "url": posting["url"], "posting": Jsonb(stored), "description": description,
           "raw": Jsonb(posting.get("raw")), "fingerprint": fingerprint}
    if current and current["status"] != "Not applied yet":
        conn.execute(f"""UPDATE jobs SET title=%(title)s,company=%(company)s,employer_key=%(employer)s,
                             posting=%(posting)s,description_digest=%(description)s,{PUBLISHED},
                             review_fingerprint=%(fingerprint)s
                         WHERE id=%(id)s AND {JOB_CHANGED} AND NOT (posting @> '{{"tracker_import":true}}')""", job)
        return False
    envelope = screening_envelope(posting, profile, conn=conn)
    material, profile = envelope["posting"], envelope["profile"]
    version = assessment_version(material, profile, POLICY)
    if fingerprint:
        envelope["review_fingerprint"] = fingerprint
    envelope["employer_key"] = employer
    if current and current["current_version"] == version:
        updates = {key: posting.get(key) for key in ("application_url", index_version.INDEX_BOARD_VERSION)
                   if current[key] != posting.get(key)}
        if updates or current["url"] != posting["url"] or current["review_fingerprint"] != fingerprint:
            conn.execute(f"""UPDATE jobs SET url=%(url)s,posting=posting || %(updates)s,{PUBLISHED},
                                 review_fingerprint=%(fingerprint)s WHERE id=%(id)s""", job | {"updates": Jsonb(updates)})
        existing = conn.execute(f"""SELECT state,({WORKDAY_READY_RETRY}) AS detail_retry
            FROM assessments WHERE version=%(version)s""",
            {"version": version, "page_ready": workday_page_ready(material)}).fetchone()
        if existing:
            return ((existing["detail_retry"] or existing["state"] in RETRYABLE_ASSESSMENT_STATES)
                    and queue_assessment(conn, version, job_id, run_id, envelope))
    if current:
        current_version = current["current_version"]
        previous_version = current["previous_assessment_version"]
        previous = conn.execute(f"""SELECT version,{SCREENING_INPUT} AS input,{SCREENING_TEXT} AS description_body,
                                           state,result FROM assessments a
                                    WHERE job_id=%s AND version IN (%s,%s)
                                    AND input->>'policy'=%s
                                    AND state IN ('queued','running','complete')
                                    ORDER BY (version=%s) DESC LIMIT 1""",
                                (job_id, current_version, previous_version, POLICY, current_version)).fetchone()
        if previous:
            screening_inputs(conn, [previous])
            old_posting, old_profile = previous["input"]["posting"], previous["input"]["profile"]
            try:
                old_posting = with_board_facts(old_posting, conn=conn)
            except LookupError:  # The index no longer holds the version needed to rebuild the context.
                old_posting = None
            if old_posting is not None and assessment_version(old_posting, old_profile, POLICY) == previous["version"]:
                previous_result = previous["result"] or {}
                conflict = (previous["input"].get("preference_conflict") if previous["state"] in ("queued", "running")
                            else previous_result.get("preference_conflict"))
                if conflict and old_posting.get("description") == material.get("description"):
                    envelope["preference_conflict"] = conflict
                reusable = old_profile == profile or (
                    old_profile.get("criteria") == profile["criteria"]
                    and previous["state"] == "complete"
                    and previous_result.get("outcome") == "excluded"
                    and previous_result.get("exclusion_basis") == "criteria"
                )
                if (previous["version"] == current_version and reusable
                        and screening_content(old_posting, previous["input"].get("employer_key"))
                        == screening_content(material, employer)):
                    conn.execute(f"""UPDATE jobs SET company=%(company)s,url=%(url)s,posting=%(posting)s,{PUBLISHED},
                                         review_fingerprint=%(fingerprint)s
                                     WHERE id=%(id)s AND {JOB_CHANGED}""", job)
                    return False
    previous = conn.execute(
        f"""INSERT INTO jobs(id,title,company,employer_key,url,current_version,posting,description_digest,
                             posting_published,review_fingerprint)
           VALUES (%(id)s,%(title)s,%(company)s,%(employer)s,%(url)s,%(version)s,%(posting)s,%(description)s,
                   {PUBLISHED_AT},%(fingerprint)s)
           ON CONFLICT (workspace_id,id) DO UPDATE SET title=excluded.title,company=excluded.company,
           employer_key=excluded.employer_key,
           url=excluded.url,posting=excluded.posting,
           description_digest=excluded.description_digest,
           posting_published=COALESCE(excluded.posting_published,jobs.posting_published),
           review_fingerprint=excluded.review_fingerprint
           RETURNING current_version""",
        job | {"version": version},
    ).fetchone()["current_version"]
    inserted = queue_assessment(conn, version, job_id, run_id, envelope)
    if previous != version:
        replace_assessment(conn, job_id, previous, version)
    return inserted


def as_job(posting, key):
    """An opening's posting under the key its job started with. The job keeps its identity, and its checks, whichever
    board lists the opening now."""
    if posting["key"] == key:
        return posting
    if posting["key"].startswith("workday:"):
        posting = {**posting, workday.SOURCE_POSTING_KEY: posting["key"]}
    return {**posting, "key": key}


def ingest_posting(conn, opening, profile, run_id, *, ranked=False):
    """Save a shared opening as the workspace's one job for it, and report the job and whether it queued screening.
    The job of a posting the index moved to another opening follows it, and a decision saved before the index held
    the opening is found by its link."""
    posting = opening["posting"]
    job = conn.execute("""SELECT id,status,opening_id,ranked,posting->>'key' AS key FROM jobs
                          WHERE opening_id=%(opening)s OR id=%(native)s OR (opening_id IS NULL AND url=%(url)s)
                          ORDER BY (opening_id=%(opening)s) IS TRUE DESC,id=%(native)s DESC,id LIMIT 1 FOR UPDATE""",
                       {"opening": opening["id"], "native": posting_id(posting), "url": posting["url"]}).fetchone()
    decided = job is not None and job["status"] != "Not applied yet"
    # A tracked application still gets posting updates after the employer is blocked.
    if not decided and employer_blocked(conn, [posting_employer_key(posting)]):
        return None, False
    # A decided job shows the posting it was decided on, so another board's listing changes nothing.
    queued = (False if decided and job["key"] != posting["key"]
              else version_posting(conn, as_job(posting, job["key"]) if job else posting, profile, run_id))
    job_id = job["id"] if job else posting_id(posting)
    if job is None or job["opening_id"] != opening["id"] or (ranked and not job["ranked"]):
        conn.execute("UPDATE jobs SET opening_id=%s,ranked=ranked OR %s WHERE id=%s", (opening["id"], ranked, job_id))
    return job_id, queued


def keep_one_job(conn, opening_ids):
    """Leave each workspace one job for each of these openings: the one with a decision, else one a person acted on,
    else one already screened, on the posting the opening shows if it can. A copy no person acted on goes with its
    checks, and any other stays as history."""
    # A decision locks its job, so one made meanwhile is seen here.
    conn.execute("SELECT 1 FROM jobs WHERE opening_id=ANY(%s) ORDER BY workspace_id,id FOR UPDATE", (opening_ids,))
    conn.execute(f"""
        WITH openings AS (
            SELECT j.workspace_id,j.id,{UNTOUCHED} AS untouched,
                   bool_or(j.ranked) OVER (PARTITION BY j.workspace_id,j.opening_id) AS ranked,
                   row_number() OVER (PARTITION BY j.workspace_id,j.opening_id ORDER BY
                       j.status='Not applied yet',j.status='Decided not to apply',({UNTOUCHED}),NOT EXISTS (
                           SELECT FROM assessments a WHERE (a.workspace_id,a.version)=(j.workspace_id,j.current_version)
                           AND a.state='complete'),
                       j.posting->>'index_board_version' IS DISTINCT FROM o.current_version,j.id)=1 AS kept
            FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id WHERE j.opening_id=ANY(%s)
        ), kept AS (
            UPDATE jobs j SET ranked=true FROM openings o
            WHERE (j.workspace_id,j.id)=(o.workspace_id,o.id) AND o.kept AND o.ranked AND NOT j.ranked
        ), history AS (
            UPDATE jobs j SET opening_id=NULL FROM openings o
            WHERE (j.workspace_id,j.id)=(o.workspace_id,o.id) AND NOT o.kept AND NOT o.untouched
        ), checks AS (
            DELETE FROM assessments a USING openings o
            WHERE (a.workspace_id,a.job_id)=(o.workspace_id,o.id) AND NOT o.kept AND o.untouched
        ), revised AS (
            -- An open inbox reads its jobs again, so no card outlives its job.
            UPDATE inbox_revision r SET revision=revision+1
            WHERE EXISTS (SELECT FROM openings o WHERE o.workspace_id=r.workspace_id AND NOT o.kept)
        )
        DELETE FROM jobs j USING openings o
        WHERE (j.workspace_id,j.id)=(o.workspace_id,o.id) AND NOT o.kept AND o.untouched""", (opening_ids,))


_USE_CURRENT_STAGE = object()


def record_status(conn, job_id: str, status: str, *, closed_at_stage=_USE_CURRENT_STAGE) -> int | None:
    """Set a job's application status and return the ID of any new event."""
    old = conn.execute("SELECT status FROM jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if old is None:
        return None
    previous_status = old["status"]
    previous_stage = None
    if status in CLOSED_APPLICATION_STATUSES:
        if previous_status in APPLICATION_STAGES:
            previous_stage = previous_status
        elif previous_status in CLOSED_APPLICATION_STATUSES:
            previous_event = conn.execute("""SELECT closed_at_stage FROM application_events
                WHERE job_id=%s AND status=%s ORDER BY id DESC LIMIT 1""", (job_id, previous_status)).fetchone()
            previous_stage = previous_event["closed_at_stage"] if previous_event else None
        if closed_at_stage is _USE_CURRENT_STAGE:
            closed_at_stage = previous_stage
    else:
        closed_at_stage = None
    if previous_status == status and previous_stage == closed_at_stage:
        return None
    if previous_status != status and status == "Not applied yet":
        conn.execute("""UPDATE jobs SET status=%s, posting_clicked_at=NULL,
                        application_prompt_dismissed=false WHERE id=%s""", (status, job_id))
    elif previous_status != status:
        conn.execute("UPDATE jobs SET status=%s WHERE id=%s", (status, job_id))
    return conn.execute(
        "INSERT INTO application_events(job_id,status,closed_at_stage) VALUES (%s,%s,%s) RETURNING id",
        (job_id, status, closed_at_stage),
    ).fetchone()["id"]
