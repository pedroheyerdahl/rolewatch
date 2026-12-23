"""Accounts: sign-up, seats, profiles, search criteria, blocked employers, and who is due a search."""
import json
from datetime import datetime
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .config import INDEX_WORKSPACE_ID, LOCAL_WORKSPACE_ID, open_signup_cap
from .criteria import criteria_from, search_setup_error
from .employer_names import employer_key
from .store import SCHEMA_LOCK, WorkspaceBlocked, db

# Bound what a single workspace can send the model: the profile travels with every
# assessment, and each re-screen replays it across the whole inbox. ~256 KB is roughly
# eight times a large résumé-derived profile. shortcut: generous char bound, tighten if
# legitimate profiles approach it.
MAX_PROFILE_BYTES = 256 * 1024


class ProfileTooLarge(ValueError):
    """The submitted profile exceeds the per-workspace storage and model-input bound."""


class SignupCapacityReached(RuntimeError):
    """The open pilot has reached its workspace cap."""


def workspace_id_for_subject(auth_subject: str) -> UUID | None:
    with db(control=True) as conn:
        row = conn.execute("SELECT id,blocked_at FROM rolewatch_control.workspaces WHERE auth_subject=%s",
                           (auth_subject,)).fetchone()
        if row is None:
            return None
        if row["blocked_at"] is not None:
            raise WorkspaceBlocked
        return row["id"]


def occupied_seats(conn) -> int:
    # Blocked workspaces release their seat so an admin can reclaim capacity from abuse.
    return conn.execute(
        "SELECT count(*) AS total FROM rolewatch_control.workspaces WHERE blocked_at IS NULL AND id<>%s",
        (INDEX_WORKSPACE_ID,),
    ).fetchone()["total"]


def pilot_at_capacity(conn, cap: int | None) -> bool:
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
        if pilot_at_capacity(conn, cap):
            raise SignupCapacityReached
        workspace_id = uuid4()
        conn.execute("INSERT INTO rolewatch_control.workspaces (id, auth_subject, email) VALUES (%s,%s,%s)",
                     (workspace_id, auth_subject, email))
        initialize_workspace(conn, workspace_id)
        return workspace_id, True


def record_workspace_activity(workspace_id: UUID, email: str | None, locale: str | None = None):
    with db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_control.workspaces
            SET last_activity_at=now(),email=COALESCE(%s,email),locale=COALESCE(%s,locale) WHERE id=%s""",
                     (email, locale, workspace_id))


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


def employer_keys(conn, name: str) -> list[str]:
    """The registry keys a typed or shown employer name stands for: its own key, and the key of each employer the
    registry shows by that name, such as a board's own name for its employer."""
    return sorted({employer_key(name), *(row["key"] for row in conn.execute(
        "SELECT key FROM rolewatch_index.employers WHERE lower(name)=lower(%s)", (name,)))} - {""})


def employer_blocked(conn, keys: list[str]) -> bool:
    return bool(conn.execute("SELECT 1 FROM employer_exclusions WHERE key=ANY(%s)", (keys,)).fetchone())


def initialize_workspace(conn, workspace_id: UUID):
    conn.execute("INSERT INTO profile(workspace_id,data) VALUES (%s,%s)",
                 (workspace_id, Jsonb({"facts": [], "languages": []})))
    conn.execute("INSERT INTO inbox_revision(workspace_id) VALUES (%s)", (workspace_id,))


def enqueue_run(conn, kind: str, *, created_at: datetime | None = None):
    run_id = uuid4()
    conn.execute("""INSERT INTO runs(id,kind,created_at) VALUES (%s,%s,COALESCE(%s,now()))""",
                 (run_id, kind, created_at))
    return run_id
