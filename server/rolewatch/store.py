"""Postgres connections: pools, the bound workspace, locks, the worker slot, and AI replies saved for reuse."""
import os
import subprocess
import sys
from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import index_version
from .posting_facts import PostingFacts

DEFAULT_DB_URL = "postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch"
SCHEMA_LOCK = "SELECT pg_advisory_xact_lock(111916)"
FACT_READ_LOCK = 111931
# One worker at a time holds this for its whole life. A deploy starts the new worker while the old one drains, and two
# worker pools do not fit the database's connection limit, so the new one waits here until the old exits.
WORKER_SLOT_LOCK = 111944
# A process that claims work holds this lock, keyed by its owner ID, for its whole life (own_work). A claim's owner is
# alive exactly while the lock is held: a process that dies loses its session and so its lock, and a live one keeps
# its claims however long a pause, a busy pool or a slow write lasts. Claims need no lease to renew.
WORK_OWNER_LOCK = 111945
WORKER_SLOT_POLL_SECONDS = 2
API_POOL_SIZE = 8
# A database that is out of connections frees some within seconds, as a deploy's old containers finish. Starting
# processes wait for one this long instead of crashing, which a deploy would count as a failed release.
CONNECT_RETRY_SECONDS = 60

_workspace = ContextVar[UUID | None]("rolewatch_workspace", default=None)
_pool = ContextVar[ConnectionPool | None]("rolewatch_pool", default=None)
_run_claim = ContextVar[UUID | None]("rolewatch_run_claim", default=None)
_worker_stopping = ContextVar[Event | None]("rolewatch_worker_stopping", default=None)


class WorkspaceNotFound(LookupError):
    """The authenticated account has no usable workspace."""


class WorkspaceBlocked(RuntimeError):
    """Pilot access was suspended by an admin."""

    work_deferred = True

    def __init__(self):
        super().__init__("This workspace is blocked.")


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


def saved_posting_facts(step_digest: str, read_digest: str) -> PostingFacts | None:
    """The facts a step saved for what it read, or None when none match both digests or the saved JSON no longer fits."""
    with db(control=True) as conn:
        row = conn.execute("SELECT facts FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                           (bytes.fromhex(step_digest), bytes.fromhex(read_digest))).fetchone()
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
                     (bytes.fromhex(step_digest), bytes.fromhex(read_digest), Jsonb(payload),
                      None if reply is None else bytes.fromhex(reading_digest), None if reply is None else Jsonb(reply)))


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


def current_workspace_id() -> UUID | None:
    return _workspace.get()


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
