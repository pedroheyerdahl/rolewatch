from concurrent.futures import CancelledError, ThreadPoolExecutor
from decimal import Decimal
from random import Random

import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.errors import CheckViolation, DivisionByZero, LockNotAvailable, RaiseException
from psycopg import sql
from psycopg.types.json import Jsonb

from rolewatch import screening_runs
from rolewatch import api, pilot, store, worker
from rolewatch.config import LOCAL_SUBJECT, LOCAL_WORKSPACE_ID
from rolewatch.paid_usage import record_usage, reserve_call
from tests.search_fixtures import insert_legacy_run

def new_workspace(subject):
    email = f"{subject.removeprefix('user_')}@example.test"
    store.allow_workspace_email(email)
    workspace, _ = store.provision_workspace(subject, email)
    return workspace


def workspace_scope(subject):
    workspace_id = store.workspace_id_for_subject(subject)
    if workspace_id is None:
        raise store.WorkspaceNotFound(subject)
    return store.bind_workspace(workspace_id)


def insert_job(job_id, company='Example'):
    with store.db() as conn:
        conn.execute('''INSERT INTO jobs(id,title,company,url,current_version,posting)
            VALUES (%s, 'Engineer', %s, 'https://example.test/job', 'v1', %s)''',
            (job_id, company, Jsonb({'raw': {}})))


def record_legacy_status(conn, job_id, status):
    conn.execute('UPDATE jobs SET status=%s WHERE id=%s', (status, job_id))
    conn.execute('INSERT INTO application_events(job_id,status) VALUES (%s,%s)', (job_id, status))


def test_company_block_matches_existing_jobs_and_new_leads(disposable_database):
    from rolewatch.queues import NOT_BLOCKED

    with store.bind_workspace(new_workspace('user_company_block')):
        company = '  Straße\t Labs  '
        insert_job('existing', company)
        alias = api.block_company(api.BlockCompanyRequest(name='Straße Labs', blocked=True))['name']
        with store.db() as conn:
            assert not conn.execute(f'SELECT 1 FROM jobs j WHERE {NOT_BLOCKED}').fetchone()
            assert store.lead_suppression(conn, 'https://example.test/job', company) == 'excluded'
        api.block_company(api.BlockCompanyRequest(name=alias, blocked=False))
        with store.db() as conn:
            assert conn.execute(f'SELECT 1 FROM jobs j WHERE {NOT_BLOCKED}').fetchone()
            assert store.lead_suppression(conn, 'https://example.test/job', company) is None
            conn.execute('INSERT INTO employer_exclusions(name) VALUES (%s)', ('strasse labs',))
            assert store.lead_suppression(conn, 'https://example.test/job', company) == 'excluded'


@pytest.mark.parametrize("multiple", [False, True], ids=["local-default", "workos-selection"])
def test_jev_replays_the_selected_workspace(unmigrated_database, monkeypatch, capsys, multiple):
    import json
    from uuid import uuid4

    from rolewatch import jev

    store.migrate(provision_local=not multiple)
    workspaces = {"selected": LOCAL_WORKSPACE_ID}
    if multiple:
        workspaces = {name: new_workspace(f"user_{name}") for name in ("selected", "other")}
        monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    run_id = uuid4()
    for name, workspace_id in workspaces.items():
        receipt = {"id": "board", "name": name, "title_triage_sample": {"decisions": {name: False}}}
        url = f"https://api.ashbyhq.com/posting-api/job-board/{name}"
        with store.bind_workspace(workspace_id), store.db() as conn:
            conn.execute("INSERT INTO sources(id,name,kind,url) VALUES ('board',%s,'ashby',%s)", (name, url))
            conn.execute("INSERT INTO runs(id,kind,state,sources) VALUES (%s,'live','complete',%s)",
                         (run_id, Jsonb([receipt])))
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "fixture")
    monkeypatch.setattr(jev, "compare_title_triage", lambda sample, _key, *, board, saved_postings: {
        "decisions": sample["decisions"], "url": board["url"],
    })
    args = ["jev", str(run_id), "--title-details"]
    monkeypatch.setattr("sys.argv", args)
    if multiple:
        with pytest.raises(SystemExit) as error:
            jev.main()
        assert error.value.code == 2
        assert "Select one with --workspace" in capsys.readouterr().err
        args.extend(["--workspace", str(workspaces["selected"])])
    jev.main()
    assert json.loads(capsys.readouterr().out)["boards"] == [
        {"id": "board", "name": "selected", "decisions": {"selected": False},
         "url": "https://api.ashbyhq.com/posting-api/job-board/selected"},
    ]


def test_workspace_search_path_has_no_public_fallback(disposable_database):
    new_workspace('user_registered')
    with store.db() as conn:
        conn.execute('CREATE TABLE public.legacy_private_data (id int)')
    outer_url = store.database_url()
    with workspace_scope('user_registered'), store.db() as conn:
        assert conn.execute("SELECT to_regclass('legacy_private_data') AS relation").fetchone() == {'relation': None}
        assert conn.execute("SELECT 1 FROM pg_extension WHERE extname='vector'").fetchone() is None
    assert store.database_url() == outer_url


def test_local_migration_moves_public_workspace_data_in_place(unmigrated_database, monkeypatch, tmp_path):
    def snapshot(conn, schema, tables):
        return {
            table: conn.execute(sql.SQL("""
                SELECT %s::regclass::oid AS oid, jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)) AS rows
                FROM {} AS t
            """).format(sql.Identifier(schema, table)), (f"{schema}.{table}",)).fetchone()
            for table in tables
        }

    with store.db() as conn:
        store._migrate_workspace(conn)
        conn.execute("""INSERT INTO profile(data) VALUES ('{"facts":[],"languages":["pt"]}')""")
        run_id = store.enqueue_run(conn, "search")
        conn.execute("UPDATE runs SET state='running', collection_started_at=now() WHERE id=%s", (run_id,))
        for job in ("pending-review", "tracked"):
            conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                VALUES (%s,'Engineer','Example','https://example.test/job',%s,'{}')""", (job, job))
        version = "pending-review"
        conn.execute("""INSERT INTO assessments(version,job_id,run_id,state,input,result)
            VALUES (%s,%s,%s,'review','{}','{"outcome":"needs_review","review_question":"Did you lead it?"}')""",
                     (version, version, run_id))
        store.record_status(conn, "tracked", "Submitted")
        event_id = store.record_status(conn, "tracked", "Interviewing")
        api.record_decision(conn, "tracked", "tracked", "apply", "review", "", {})
        conn.execute("INSERT INTO screening_usage(day,used,preferred_attempts) VALUES (CURRENT_DATE,123,2)")
        tables = [row["tablename"] for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")]
        before = snapshot(conn, "public", tables)
        conn.execute("CREATE TABLE public.unrelated (id int)")

    monkeypatch.setattr("sys.argv", ["rolewatch.pilot", "migrate"])
    with monkeypatch.context() as wrong_auth:
        wrong_auth.setenv("ROLEWATCH_AUTH_MODE", "workos")
        with pytest.raises(RuntimeError, match="Use a separate database for WorkOS"):
            pilot.main()
    failed_sql = tmp_path / "fail_after_move.sql"
    failed_sql.write_text("SELECT 1 / 0")
    with monkeypatch.context() as failed:
        failed.setattr(store, "WORKSPACE_MIGRATIONS", (*store.WORKSPACE_MIGRATIONS, failed_sql))
        with pytest.raises(DivisionByZero):
            store.migrate(provision_local=True)
    with store.db() as conn:
        assert snapshot(conn, "public", tables) == before
        assert conn.execute("SELECT to_regnamespace('rolewatch_control') AS control").fetchone()["control"] is None

    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "true")
    monkeypatch.setenv("ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES", "1")
    monkeypatch.delenv("ROLEWATCH_OPENAI_DAILY_CALL_LIMIT", raising=False)
    monkeypatch.delenv("ROLEWATCH_EXA_DAILY_CALL_LIMIT", raising=False)
    pilot.main()
    assert store.migrate(provision_local=True) == 0
    assert store.workspace_id_for_subject(LOCAL_SUBJECT) == LOCAL_WORKSPACE_ID
    with store.db() as conn:
        assert snapshot(conn, store._workspace_schema(LOCAL_WORKSPACE_ID), tables) == before
        assert conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall() == [
            {"tablename": "unrelated"},
        ]
        assert conn.execute("SELECT count(*) FROM rolewatch_control.invitations").fetchone()["count"] == 0
    with TestClient(api.app) as client:
        assert client.get("/api/profile").json()["languages"] == ["pt"]
        assert client.get("/api/jobs/pending-review").json()["review_question"] == "Did you lead it?"
        assert client.get("/api/session/access").status_code == 404
        assert client.get("/api/admin/workspaces").status_code == 403
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        assert store.record_status(conn, "tracked", "Offer") > event_id


@pytest.mark.parametrize("workos", [True, False], ids=["workos-on-local", "local-on-workos"])
def test_entry_points_reject_a_database_for_the_other_auth_mode(unmigrated_database, token, monkeypatch, workos):
    store.migrate(provision_local=workos)
    if not workos:
        new_workspace("user_existing")
        monkeypatch.delenv("ROLEWATCH_AUTH_MODE")
    match = "Use a separate database for WorkOS" if workos else "Use a separate database for local Rolewatch"
    monkeypatch.setattr(worker.WorkspaceDispatcher, "dispatch", lambda *_: pytest.fail("Worker started"))
    monkeypatch.setattr("sys.argv", ["rolewatch.pilot", "migrate"])
    for start in (pilot.main, worker.main):
        with pytest.raises(RuntimeError, match=match):
            start()
    with pytest.raises(RuntimeError, match=match), TestClient(api.app):
        pytest.fail("API started")
    store.require_database_schema(local=workos)


def test_current_hosted_data_is_unchanged_by_workspace_runtime_migration(unmigrated_database, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(store, "CONTROL_MIGRATIONS", store.CONTROL_MIGRATIONS[:6])
        store.migrate()
        workspace_id = new_workspace("user_existing")
    with store.bind_workspace(workspace_id):
        insert_job("existing")
        with store.db() as conn:
            store.record_status(conn, "existing", "Submitted")
            conn.execute("""INSERT INTO rolewatch_control.provider_usage
                (workspace_id, day, provider, calls, estimated_dollars)
                VALUES (%s,CURRENT_DATE,'exa',3,0.75)""", (workspace_id,))
            jobs = conn.execute("SELECT * FROM jobs").fetchall()
            history = conn.execute("SELECT * FROM application_events").fetchall()
            workspaces = conn.execute("SELECT * FROM rolewatch_control.workspaces").fetchall()
            usage = conn.execute("SELECT * FROM rolewatch_control.provider_usage").fetchall()
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "ci")
    monkeypatch.setattr("sys.argv", ["rolewatch.pilot", "migrate"])
    pilot.main()
    store.require_database_schema(local=False)
    with store.bind_workspace(workspace_id), store.db() as conn:
        assert conn.execute("SELECT * FROM jobs").fetchall() == jobs
        assert conn.execute("SELECT * FROM application_events").fetchall() == history
        assert conn.execute("SELECT * FROM rolewatch_control.workspaces").fetchall() == workspaces
        assert conn.execute("SELECT * FROM rolewatch_control.provider_usage").fetchall() == usage


def test_posting_identity_lock_is_scoped_to_its_workspace(disposable_database, monkeypatch, profile):
    alice = new_workspace('user_alice')
    bob = new_workspace('user_bob')
    monkeypatch.setenv('DATABASE_URL', make_conninfo(store.database_url(), options='-c lock_timeout=1000'))
    monkeypatch.setenv('ROLEWATCH_OPENAI_DAILY_CALL_LIMIT', '10')
    posting = {'company': 'Example', 'title': 'Engineer', 'key': 'web:first',
               'url': 'https://example.test/jobs/first', 'description': 'First posting'}
    other = {**posting, 'key': 'web:second', 'url': 'https://example.test/jobs/second'}

    with store.bind_workspace(alice), store.db() as first:
        assert store.ingest_posting(first, posting, profile, store.enqueue_run(first, 'live'))[1]
        with store.bind_workspace(bob), store.db() as second:
            assert store.ingest_posting(second, posting, profile, store.enqueue_run(second, 'live'))[1]
        assert reserve_call('openai', Decimal('0.01'))[0] == alice
        with pytest.raises(LockNotAvailable), store.db() as competing:
            store.ingest_posting(competing, other, profile, store.enqueue_run(competing, 'live'))


def test_api_pool_reuses_connections_without_leaking_workspace(disposable_database, monkeypatch):
    alice = new_workspace('user_alice')
    bob = new_workspace('user_bob')
    monkeypatch.setenv('PGOPTIONS', '-c jit=on -c lock_timeout=500ms')
    with store.connection_pool() as pool, store.bind_connection_pool(pool):
        pool.wait()
        with store.bind_workspace(alice):
            insert_job('alice-job')
            with store.db() as conn:
                backend = conn.info.backend_pid
        with store.bind_workspace(bob), store.db() as conn:
            assert conn.info.backend_pid == backend
            assert not conn.execute('SELECT id FROM jobs').fetchall()
        with store.db() as conn:
            assert conn.info.backend_pid == backend
            assert conn.execute("SELECT to_regclass('jobs') AS table").fetchone()['table'] is None
            assert conn.execute("SHOW jit").fetchone() == {'jit': 'off'}
            assert conn.execute("SHOW lock_timeout").fetchone() == {'lock_timeout': '500ms'}


def test_worker_claims_screening_across_workspace_table_layouts(disposable_database, profile):
    from tests.search_fixtures import POSTING

    alice = new_workspace('user_alice')
    bob = new_workspace('user_bob')
    with store.bind_workspace(bob), store.db() as conn:
        # Older workspaces can have the same columns in a different physical order.
        conn.execute("ALTER TABLE runs DROP COLUMN error, ADD COLUMN error text")
        conn.execute("ALTER TABLE assessments DROP COLUMN retry_at, ADD COLUMN retry_at timestamptz")
        run_id = store.enqueue_run(conn, 'live')
        assert store.version_posting(conn, POSTING, profile, run_id)
        store.record_presence(conn, 'fixture', [store.posting_id(POSTING)])
        screening_runs.settle_run(conn, run_id, collected=True)

    with store.connection_pool() as pool, store.bind_connection_pool(pool):
        pool.wait()
        with store.bind_workspace(alice), store.db() as conn:
            backend = conn.info.backend_pid
            # Repeat the queries enough times to trigger psycopg's default preparation.
            for _ in range(6):
                assert screening_runs.claim_work(conn) == (None, [])

        with store.bind_workspace(bob), store.db() as conn:
            assert conn.info.backend_pid == backend
            run, tasks = screening_runs.claim_work(conn)
            assert run is None
            (task,) = tasks
            assert task['run_id'] == run_id and task['actionable']


def test_workspace_provisioning_is_atomic_on_retry(disposable_database):
    invite = ('user_same', 'same@example.test')
    store.allow_workspace_email(invite[1])
    with ThreadPoolExecutor(max_workers=2) as pool:
        (first, first_created), (second, second_created) = pool.map(
            lambda _: store.provision_workspace(*invite), range(2),
        )
    assert first == second
    assert sorted((first_created, second_created)) == [False, True]
    assert store.provision_workspace(*invite) == (first, False)
    with workspace_scope('user_same'), store.db() as conn:
        assert conn.execute('SELECT count(*) FROM profile').fetchone()['count'] == 1
        assert conn.execute('SELECT count(*) FROM sources').fetchone()['count'] == 0


@pytest.mark.parametrize("recorded_version", [0, 1, 2, 3])
def test_workspace_before_current_baseline_is_rejected_without_modification(disposable_database, recorded_version):
    workspace = new_workspace('user_old')
    with store.bind_workspace(workspace), store.db() as conn:
        conn.execute("UPDATE profile SET data=jsonb_set(data, '{languages}', '[\"pt\"]')")
        if recorded_version:
            conn.execute('DELETE FROM schema_migrations')
            conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (recorded_version,))
        else:
            conn.execute('DROP TABLE schema_migrations')
    with pytest.raises(RuntimeError, match='older than the supported baseline'):
        store.migrate()
    with store.bind_workspace(workspace), store.db() as conn:
        assert store.profile_data(conn)['languages'] == ['pt']


@pytest.mark.parametrize("criteria, schedule, expected_criteria, expected_schedule", [
    ({'employer_location_mode': 'exclude', 'employer_locations': ['US'], 'salary_reference': 100000,
      'salary_preferred': 120000, 'employer_preference': 'remote', 'residence': 'BR'},
     {'mode': 'interval', 'minutes': 60}, {'employer_locations': [], 'residence': 'BR'},
     {'mode': 'daily', 'times': [], 'timezone': 'America/Sao_Paulo'}),
    ({'employer_locations': ['US', 'LATAM'], 'residence': 'BR'},
     {'mode': 'cron', 'expression': '0 8 * * *', 'timezone': 'Europe/Lisbon'},
     {'employer_locations': [], 'residence': 'BR'}, {'mode': 'daily', 'times': [], 'timezone': 'Europe/Lisbon'}),
    ({'employer_locations': ['US'], 'residence': 'BR'},
     {'mode': 'daily', 'times': ['08:00'], 'timezone': 'America/Sao_Paulo'},
     {'employer_locations': ['US'], 'residence': 'BR'},
     {'mode': 'daily', 'times': ['08:00'], 'timezone': 'America/Sao_Paulo'}),
    ({}, None, {}, {'mode': 'daily', 'times': ['08:00'], 'timezone': 'America/Sao_Paulo'}),
    ({}, {'mode': 'weekly', 'times': ['09:30'], 'weekdays': [0]}, {},
     {'mode': 'weekly', 'times': ['09:30'], 'weekdays': [0], 'timezone': 'America/Sao_Paulo'}),
])
def test_current_workspace_upgrade_cleans_obsolete_settings(unmigrated_database, monkeypatch,
                                                           criteria, schedule, expected_criteria, expected_schedule):
    with monkeypatch.context() as previous:
        previous.setattr(store, 'WORKSPACE_MIGRATIONS', store.WORKSPACE_MIGRATIONS[:1])
        store.migrate()
        workspace = new_workspace('user_settings')
        with store.bind_workspace(workspace), store.db() as conn:
            conn.execute('ALTER TABLE profile ADD COLUMN search_times text[]')
            conn.execute('UPDATE profile SET data=%s, search_times=%s',
                         (Jsonb({'facts': [], 'languages': ['pt'], 'criteria': criteria, 'search_schedule': schedule}),
                          ['08:00']))
    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        saved = conn.execute('SELECT data FROM profile').fetchone()['data']
        assert saved['criteria'] == expected_criteria
        assert saved.get('search_schedule') == expected_schedule
        assert saved['languages'] == ['pt']
        # The deployed v4 API and worker still select this column during rollout.
        assert conn.execute("SELECT search_times FROM profile").fetchone()['search_times'] == ['08:00']


def test_workspace_upgrade_preserves_preference_update_history(unmigrated_database, monkeypatch):
    with monkeypatch.context() as previous:
        previous.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:20])  # Through v23.
        store.migrate()
        workspace = new_workspace("user_rescreen_migration")
        with store.bind_workspace(workspace), store.db() as conn:
            update_id = store.enqueue_run(conn, "live")
            refresh_id = store.enqueue_run(conn, "live")
            receipt = {"id": "screening:openai_quota", "stage": "screening", "state": "partial"}
            conn.execute("UPDATE runs SET state='partial',sources=%s WHERE id=%s",
                         (Jsonb([{"id": "criteria", "state": "ok"}, receipt]), update_id))
    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        runs = {row["id"]: row for row in conn.execute("SELECT id,kind,state,sources FROM runs")}
        assert runs[update_id] == {"id": update_id, "kind": "rescreen", "state": "partial", "sources": [receipt]}
        assert runs[refresh_id]["kind"] == "live"


def test_workspace_upgrade_applies_saved_review_answers(unmigrated_database, monkeypatch):
    v24 = store.WORKSPACE_MIGRATIONS[:21]
    old_control = store.CONTROL_MIGRATIONS[:4]
    tables = ("checkpoint_writes", "checkpoint_blobs", "checkpoints", "checkpoint_migrations")
    result = {"outcome": "needs_review", "reason": "Previous assessment", "review_question": "Did you lead it?",
              "evidence": [{"quote": "Lead the project"}], "screening_stage": "assessment",
              "work_location": {"arrangement": "remote"}}
    answers = {"queued": "I led it.", "running": "", "error": "I answered before the retry failed."}
    with monkeypatch.context() as old:
        old.setattr(store, "WORKSPACE_MIGRATIONS", v24)
        old.setattr(store, "CONTROL_MIGRATIONS", old_control)
        store.migrate()
        workspace = new_workspace("user_review_upgrade")
        with store.bind_workspace(workspace):
            insert_job("opening")
            with store.db() as conn:
                for table in tables:
                    conn.execute(sql.SQL("CREATE TABLE {} (thread_id text)").format(sql.Identifier(table)))
                runs = {}
                for state, note in (*answers.items(), ("review", None)):
                    run_id = store.enqueue_run(conn, "rescreen")
                    runs[state] = run_id
                    conn.execute("UPDATE runs SET state='paused' WHERE id=%s", (run_id,))
                    review = Jsonb({"decision": "accept", "note": note}) if note is not None else None
                    conn.execute("""INSERT INTO assessments(version,job_id,run_id,state,input,review,result,attempts)
                        VALUES (%s,'opening',%s,%s,'{}',%s,%s,3)""", (state, run_id, state, review, Jsonb(result)))
                assert screening_runs.settle_run(conn, runs["error"]) == "partial"
                finished_at = conn.execute("SELECT finished_at FROM runs WHERE id=%s", (runs["error"],)).fetchone()["finished_at"]
                conn.execute("UPDATE jobs SET current_version='review',previous_assessment_version='running'")

    assert store.migrate() == 1
    assert store.migrate() == 0

    with store.bind_workspace(workspace), store.db() as conn:
        assert all(conn.execute("SELECT to_regclass(%s) AS name", (table,)).fetchone()["name"] is None
                   for table in tables)
        rows = {row["version"]: row for row in conn.execute("SELECT version,state,result,review FROM assessments")}
        assert rows["review"] == {"version": "review", "state": "review", "result": result, "review": None}
        assert conn.execute("SELECT current_version,previous_assessment_version FROM jobs").fetchone() == {
            "current_version": "review", "previous_assessment_version": "running",
        }
        for state, note in answers.items():
            expected = {key: value for key, value in result.items() if key != "review_question"}
            expected.update(outcome="plausible", reason=note or "User chose to accept this assessment.",
                            reviewed_by_user=True)
            assert rows[state] == {"version": state, "state": "complete", "result": expected,
                                   "review": {"decision": "accept", "note": note}}
            row = conn.execute("SELECT state,finished_at,error FROM runs WHERE id=%s", (runs[state],)).fetchone()
            assert row["state"] == "complete" and row["error"] is None and row["finished_at"]
            if state == "error":
                assert row["finished_at"] == finished_at
        assert conn.execute("SELECT revision FROM inbox_revision").fetchone()["revision"] > 0
        with pytest.raises(CheckViolation), conn.transaction():
            conn.execute("""UPDATE assessments SET review='{"decision":"accept","note":""}',state='queued',attempts=0
                            WHERE version='review'""")
        with monkeypatch.context() as old:
            old.setattr(store, "WORKSPACE_MIGRATIONS", v24)
            with pytest.raises(RuntimeError, match="newer Rolewatch release"):
                store.require_workspace_schema(conn)
            old.setattr(store, "CONTROL_MIGRATIONS", old_control)
            assert not store.control_schema_ready(conn)


def test_workspace_upgrade_applies_v4_declines_without_overwriting_application_history(unmigrated_database, monkeypatch):
    variants = {
        "current": ("v1", "Not applied yet", "queued", ""),
        "previous": ("v2", "Not applied yet", "queued", "Different work."),
        "submitted": ("v1", "Submitted", "error", "I applied anyway."),
    }
    with monkeypatch.context() as old:
        old.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:1])
        old.setattr(store, "CONTROL_MIGRATIONS", store.CONTROL_MIGRATIONS[:4])
        store.migrate()
        workspace = new_workspace("user_legacy_declines")
        with store.bind_workspace(workspace), store.db() as conn:
            run_id = insert_legacy_run(conn, "links", state="running")
            for job_id, (current_version, status, state, note) in variants.items():
                conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                                VALUES (%s,'Engineer','Example','https://example.test',%s,'{}')""",
                             (job_id, f"{job_id}-{current_version}"))
                if status == "Submitted":
                    record_legacy_status(conn, job_id, status)
                conn.execute("""INSERT INTO assessments(version,job_id,run_id,state,input,result,review)
                    VALUES (%s,%s,%s,%s,'{"mode":"model","profile":{"criteria":{}}}',%s,%s)""",
                             (f"{job_id}-v1", job_id, run_id, state,
                              Jsonb({"outcome": "needs_review", "review_question": "Interested?"}),
                              Jsonb({"decision": "decline", "note": note})))

    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        assert conn.execute("SELECT state,error FROM runs WHERE id=%s", (run_id,)).fetchone() == {
            "state": "partial", "error": "Posting-link import was retired.",
        }
        for job_id, (_, _, _, note) in variants.items():
            saved = conn.execute("SELECT state,result,review FROM assessments WHERE job_id=%s", (job_id,)).fetchone()
            assert saved == {
                "state": "complete",
                "result": {"outcome": "excluded", "reason": note or "User chose to decline this assessment.",
                           "reviewed_by_user": True},
                "review": {"decision": "decline", "note": note},
            }
        assert conn.execute("SELECT id,status FROM jobs ORDER BY id").fetchall() == [
            {"id": "current", "status": "Decided not to apply"},
            {"id": "previous", "status": "Not applied yet"},
            {"id": "submitted", "status": "Submitted"},
        ]
        assert conn.execute("SELECT job_id,status FROM application_events ORDER BY job_id").fetchall() == [
            {"job_id": "current", "status": "Decided not to apply"},
            {"job_id": "submitted", "status": "Submitted"},
        ]


def test_current_workspace_upgrade_preserves_screening_history_and_search_checkpoints(unmigrated_database, monkeypatch):
    version = 'a' * 64
    override = {'outcome': 'deferred', 'version': version}
    with monkeypatch.context() as previous:
        previous.setattr(store, 'WORKSPACE_MIGRATIONS', store.WORKSPACE_MIGRATIONS[:1])
        store.migrate()
        workspace = new_workspace('user_history')
        with store.bind_workspace(workspace):
            insert_job('opening')
            with store.db() as conn:
                run = insert_legacy_run(conn, 'search')
                conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb([
                    {'id': 'board:source', 'state': 'ok'},
                    {'id': 'agent:step:00', 'state': 'ok', 'query': 'Remote engineering',
                     'domains': [], 'seen': 0, 'jobgether_lookups': {'1': 'Timeout', '2': ''}},
                ]), run))
                conn.execute("""UPDATE jobs SET posting='{"location_scope":"brazil"}',
                    restore_override=%s,current_version=%s WHERE id='opening'""", (Jsonb(override), version))
                conn.execute("""INSERT INTO assessments(version,job_id,state,input,result)
                    VALUES (%s,'opening','complete','{}',%s)""", (version, Jsonb({
                    'outcome': 'deferred', 'location_scope': 'brazil',
                    'reason': 'Independent assessment did not establish a shared fit. Missing requirement',
                    'evidence': [{'quote': 'Positive match'}],
                })))
                conn.execute("""INSERT INTO decision_feedback(job_id,version,action,source,reason,evidence)
                    VALUES ('opening',%s,'restore','skipped','compensation','{"previous_override":{"outcome":"deferred"}}')""",
                             (version,))
                screened_restore = conn.execute("""INSERT INTO decision_feedback(job_id,version,action,source,evidence)
                    VALUES ('opening',%s,'restore','screened',%s) RETURNING id""",
                                                (version, Jsonb(override))).fetchone()['id']

    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        result = conn.execute("SELECT result FROM assessments WHERE version=%s", (version,)).fetchone()['result']
        assert result == {
            'outcome': 'needs_review', 'location_scope': 'eligible',
            'reason': 'Independent assessment did not establish a shared fit. Missing requirement',
        }
        opening = conn.execute("SELECT posting,restore_override FROM jobs WHERE id='opening'").fetchone()
        assert opening == {
            'posting': {'location_scope': 'eligible'},
            'restore_override': {'outcome': 'needs_review', 'version': version},
        }
        assert conn.execute("SELECT reason,evidence FROM decision_feedback WHERE source='skipped'").fetchone() == {
            'reason': 'Compensation did not meet my needs', 'evidence': {'previous_override': {'outcome': 'needs_review'}},
        }
        board, search = conn.execute('SELECT sources FROM runs WHERE id=%s', (run,)).fetchone()['sources']
        assert board == {'id': 'board:source', 'state': 'ok'}
        assert search['searches'] == [{'query': 'Remote engineering', 'domains': [], 'seen': 0}]
        assert search['jobgether_lookups'] == {'1': {'error': 'Timeout', 'category': 'failed'}, '2': None}
    with store.bind_workspace(workspace):
        assert api.undo('opening', api.UndoRequest(version=version, decision_id=screened_restore)) == {'undone': True}


def test_workspace_upgrade_blocks_retired_region_writes_during_rollout(unmigrated_database, monkeypatch):
    from psycopg.errors import CheckViolation

    with monkeypatch.context() as previous:
        previous.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:1])
        store.migrate()
        workspace = new_workspace("user_old_client")
    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        profile = store.profile_data(conn)
        with pytest.raises(CheckViolation), conn.transaction():
            store.save_profile(conn, {**profile, "criteria": {"employer_locations": ["LATAM"]}})
        store.save_profile(conn, {**profile, "criteria": {"employer_locations": ["BR"]}})
        assert store.saved_criteria(conn)["employer_locations"] == ["BR"]
    with store.bind_workspace(workspace):
        insert_job("opening")
        with store.db() as conn, pytest.raises(CheckViolation), conn.transaction():
            conn.execute("INSERT INTO assessments(version,job_id,input) VALUES ('v1','opening',%s)",
                         (Jsonb({"profile": {"criteria": {"employer_locations": ["LATAM"]}}}),))


def test_workspace_upgrade_restarts_affected_screening_and_keeps_history_usable(unmigrated_database, monkeypatch):
    from rolewatch import graph, matcher_replay

    posting = {"key": "test:screening-upgrade", "url": "https://example.test/job", "title": "Engineer",
               "company": "Example", "salary": "Not disclosed", "description": "Build data platforms."}
    brief = {"facts": [], "languages": [], "criteria": {"residence": "BR", "employer_locations": ["LATAM"]}}
    with monkeypatch.context() as previous:
        previous.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:1])
        store.migrate()
        workspace = new_workspace("user_old_assessment")
        with store.bind_workspace(workspace), store.db() as conn:
            run = insert_legacy_run(conn, "search")
            for key, version, state in (("history", "a" * 64, "complete"), ("interrupted", "b" * 64, "running")):
                conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting) VALUES (%s,%s,%s,%s,%s,%s)",
                             (key, posting["title"], posting["company"], posting["url"], version, Jsonb(posting)))
                conn.execute("INSERT INTO assessments(version,job_id,run_id,state,input,result) VALUES (%s,%s,%s,%s,%s,%s)",
                             (version, key, run, state, Jsonb({"posting": {**posting, "key": key}, "profile": brief,
                              "policy": store.POLICY, "mode": "manual"}), Jsonb({"outcome": "strong"}) if state == "complete" else None))
            record_legacy_status(conn, "history", "Submitted")
            conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES ('interrupted','source')")

    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        historical, = conn.execute(matcher_replay.REPLAY_ROWS).fetchall()
        assert graph.facts_gate(historical["input"]["posting"], historical["input"]["profile"]) is None
        current, = screening_runs.claim_assessments(conn)
        assert current["version"] != "b" * 64 and current["job_id"] == "interrupted" and current["actionable"]
        assert graph.facts_gate(current["input"]["posting"], current["input"]["profile"]) is None
        assert conn.execute("SELECT state FROM assessments WHERE version=%s", ("b" * 64,)).fetchone()["state"] == "superseded"


@pytest.mark.parametrize("has_evidence", [False, True])
def test_workspace_upgrade_keeps_legacy_resume_fact_on_reimport(unmigrated_database, monkeypatch, has_evidence):
    from rolewatch import resume

    source = "Built production retrieval services and shipped a hybrid search API."
    text = "At Example: " + ("Shipped a hybrid search API." if has_evidence else source)
    evidence = [{"id": "cv-example", "source": source, "owned": False}] if has_evidence else []
    with monkeypatch.context() as previous:
        previous.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:1])
        store.migrate()
        workspace = new_workspace("user_old_resume")
        with store.bind_workspace(workspace), store.db() as conn:
            store.save_profile(conn, {"facts": [{"id": "cv-example", "text": text}], "languages": [],
                "resume_evidence": evidence})
    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        profile = store.profile_data(conn)
        fact_id = resume.fact_id(source)
        assert profile["resume_evidence"] == [{**entry, "id": fact_id} for entry in evidence]
        request = resume.ResumeImport(filename="same.pdf", work_history=[{
            "id": "work_history-example", "title": "Engineer", "responsibilities": [source],
        }])
        updated = resume.merge(profile, request, "today")
        assert {"id": fact_id, "text": text} in updated["facts"]
        assert updated["resume_evidence"] == profile["resume_evidence"]


def test_current_workspace_upgrade_keeps_tracked_posting_identity(unmigrated_database, monkeypatch):
    requisition = '990a102e-3596-49ac-b527-9addc25771c4'
    native = {'company': 'Straße Labs', 'title': 'Data Engineer', 'key': 'ashby:test:' + requisition,
              'url': 'https://jobs.ashbyhq.com/example/' + requisition}
    web = {**native, 'key': 'web:example', 'url': 'https://example.test/careers/' + requisition}
    with monkeypatch.context() as previous:
        previous.setattr(store, 'WORKSPACE_MIGRATIONS', store.WORKSPACE_MIGRATIONS[:1])
        store.migrate()
        workspace = new_workspace('user_tracked')
        with store.bind_workspace(workspace), store.db() as conn:
            job_id = store.posting_id(native)
            conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,identity_keys)
                VALUES (%s,%s,%s,%s,'legacy',%s,%s)""", (job_id, native['title'], native['company'], native['url'],
                Jsonb(native), [key for key in store.identity_keys(native) if not key.startswith('uuid:')]))
            record_legacy_status(conn, job_id, 'Submitted')
    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        discovery = store.enqueue_run(conn, 'search')
        assert store.ingest_posting(conn, web, store.profile_data(conn), discovery) == (job_id, False, 'tracked')
        assert conn.execute("SELECT status FROM application_events WHERE job_id=%s", (job_id,)).fetchall() == [
            {'status': 'Submitted'},
        ]


def test_removing_a_watched_board_only_changes_the_callers_workspace(pilot_client, pilot_accounts):
    board_url = 'https://api.lever.co/v0/postings/shared'
    for subject in ('user_alice', 'user_bob'):
        with workspace_scope(subject):
            insert_job('shared-job')
            with store.db() as conn:
                board = store.add_source(conn, 'Shared board', 'lever', board_url)
                store.record_presence(conn, board['id'], ['shared-job'])

    alice, bob = pilot_accounts
    assert pilot_client.delete(f"/api/sources/{board['id']}", headers=alice).status_code == 200
    assert pilot_client.get('/api/companies', headers=alice).json()['watched'] == []
    assert not pilot_client.get('/api/jobs/shared-job', headers=alice).json()['has_live_source']
    assert pilot_client.get('/api/companies', headers=bob).json()['watched'] == [board]
    assert pilot_client.get('/api/jobs/shared-job', headers=bob).json()['has_live_source']


def test_hosted_migration_backfills_inbox_fields_and_preserves_access_and_history(unmigrated_database, monkeypatch):
    from rolewatch import pilot

    with monkeypatch.context() as previous:
        previous.setattr(store, 'WORKSPACE_MIGRATIONS', store.WORKSPACE_MIGRATIONS[:8])  # Through v11.
        store.migrate()
        workspaces = {new_workspace(subject): subject for subject in ('user_alice', 'user_bob')}
    first, other = sorted(workspaces)
    # A board's tracking parameter can exceed PostgreSQL's B-tree key limit.
    url = 'https://job-boards.greenhouse.io/example/jobs/1234?tracking=' + Random(22).randbytes(2200).hex()
    with store.bind_workspace(first):
        insert_job('existing')
        with store.db() as conn:
            conn.execute("UPDATE jobs SET url = %s, posting = %s WHERE id = 'existing'", (url,
                Jsonb({'location_scope': 'excluded', 'raw': {'first_published': '2025-01-07'}}),
            ))
            conn.execute("INSERT INTO assessments(version,job_id,state,input) VALUES ('v1','existing','error','{}')")
            store.record_status(conn, 'existing', 'Submitted')
            conn.execute("""INSERT INTO job_sources(job_id,source_id,on_board)
                VALUES ('existing','live-source',true), ('existing','inactive-source',false)""")
    with store.db() as conn:
        conn.execute("""INSERT INTO rolewatch_control.provider_usage
            (workspace_id, day, provider, calls, estimated_dollars, input_tokens, output_tokens)
            VALUES (%s, '2026-01-01', 'exa', 1, 0.50, 0, 0),
                   (%s, '2026-01-01', 'openai', 1, NULL, 10000, 1000)""", (first, first))
        # Recreate the unversioned control schema after seeding the workspace data.
        conn.execute("""
            ALTER TABLE rolewatch_control.provider_usage DROP COLUMN openai_estimated_dollars;
            ALTER TABLE rolewatch_control.provider_usage DROP COLUMN reserved_dollars;
            ALTER TABLE rolewatch_control.provider_usage DROP COLUMN unreported_dollars;
            ALTER TABLE rolewatch_control.invite_requests DROP COLUMN source;
            ALTER TABLE rolewatch_control.invite_requests DROP COLUMN notification_due_at;
            INSERT INTO rolewatch_control.invite_requests (email) VALUES ('existing-request@example.test');
            ALTER TABLE rolewatch_control.workspaces DROP COLUMN invite_source;
            DROP TABLE rolewatch_control.schema_migrations;
        """)
    with pytest.raises(RuntimeError, match='Rolewatch database needs an upgrade'):
        store.require_database_schema(local=False)

    monkeypatch.setenv('DATABASE_URL', make_conninfo(store.database_url(), options='-c lock_timeout=500ms'))
    migrate = store._migrate_workspace

    def check_registry_during_upgrade(conn):
        if conn.execute('SELECT current_schema() AS schema').fetchone()['schema'] == store._workspace_schema(first):
            assert store.workspace_id_for_subject(workspaces[other]) == other
        return migrate(conn)

    monkeypatch.setattr(store, '_migrate_workspace', check_registry_during_upgrade)
    monkeypatch.setenv('ROLEWATCH_AUTH_MODE', 'workos')
    monkeypatch.setattr('sys.argv', ['rolewatch.pilot', 'migrate'])
    pilot.main()
    store.require_database_schema(local=False)
    assert store.migrate() == 0
    with store.db() as conn:
        assert conn.execute("""SELECT provider, calls, estimated_dollars, openai_estimated_dollars, reserved_dollars
            FROM rolewatch_control.provider_usage WHERE workspace_id=%s ORDER BY provider""", (first,)).fetchall() == [
            {'provider': 'exa', 'calls': 1, 'estimated_dollars': Decimal('0.50'),
             'openai_estimated_dollars': None, 'reserved_dollars': 0},
            {'provider': 'openai', 'calls': 1, 'estimated_dollars': None,
             'openai_estimated_dollars': Decimal('0.0175'), 'reserved_dollars': 0},
        ]
        assert conn.execute("SELECT invite_source FROM rolewatch_control.workspaces ORDER BY id").fetchall() == [
            {"invite_source": None}, {"invite_source": None},
        ]
        assert conn.execute("SELECT email, notification_due_at FROM rolewatch_control.invite_requests").fetchall() == [
            {"email": "existing-request@example.test", "notification_due_at": None},
        ]

    charlie = new_workspace('user_after_migrations')
    for workspace in (first, other, charlie):
        with store.bind_workspace(workspace), store.db() as conn:
            assert conn.execute('SELECT version FROM schema_migrations ORDER BY version').fetchall() == [
                {'version': version} for version in range(store.WORKSPACE_BASELINE_VERSION, store.workspace_schema_version() + 1)
            ]
            assert conn.execute('SELECT url, posting_published, posting_location_scope FROM jobs').fetchall() == (
                [{'url': url, 'posting_published': '2025-01-07', 'posting_location_scope': 'excluded'}]
                if workspace == first else []
            )
            assert conn.execute('SELECT had_terminal_failure FROM assessments').fetchall() == (
                [{'had_terminal_failure': True}] if workspace == first else []
            )
            assert conn.execute('SELECT status FROM application_events').fetchall() == (
                [{'status': 'Submitted'}] if workspace == first else []
            )
            assert conn.execute('SELECT source_id,last_check_present FROM job_sources ORDER BY source_id').fetchall() == (
                [{'source_id': 'inactive-source', 'last_check_present': None},
                 {'source_id': 'live-source', 'last_check_present': None}] if workspace == first else []
            )


@pytest.mark.parametrize(('state', 'result'), [
    ('complete', {'outcome': 'plausible'}),
    ('queued', {'outcome': 'needs_review', 'review_question': 'Did you lead this work?'}),
])
def test_workspace_upgrade_keeps_the_available_result_for_a_pending_assessment(unmigrated_database, monkeypatch, state, result):
    with monkeypatch.context() as previous:
        previous.setattr(store, 'WORKSPACE_MIGRATIONS', store.WORKSPACE_MIGRATIONS[:5])  # Through v8.
        store.migrate()
        workspace = new_workspace('user_previous_assessment')
        with store.bind_workspace(workspace):
            insert_job('recheck')
            with store.db() as conn:
                conn.execute("""INSERT INTO assessments(version,job_id,state,input,result) VALUES
                    ('older','recheck',%s,'{}',%s), ('v1','recheck','queued','{}',NULL)""", (state, Jsonb(result)))
                conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES ('recheck','migration-source')")

    assert store.migrate() == 1
    with store.bind_workspace(workspace):
        detail = api.detail('recheck')
        assert (detail['version'], detail['outcome'], detail['previous_assessment']) == ('v1', result['outcome'], True)
        assert detail['review_question'] == result.get('review_question') and not detail['review_pending']


def test_workspace_upgrade_corrects_saved_work_arrangement_stages(unmigrated_database, monkeypatch):
    url = "https://example.test/job"
    legacy = {
        "outcome": "excluded", "location_scope": "excluded", "screening_stage": "assessment",
        "reason": "The posting rules out your selected work arrangements.",
        "evidence": [{"quote": "This role is on-site only.", "fact_ids": [], "source_url": url}],
    }
    qualification = {**legacy, "evidence": [{"quote": "Build data pipelines.", "fact_ids": ["work-1"]}]}
    with monkeypatch.context() as previous:
        previous.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:7])  # Through v10.
        store.migrate()
        workspace = new_workspace("user_work_arrangement")
        with store.bind_workspace(workspace):
            insert_job("opening")
            with store.db() as conn:
                for version, result in (("v1", legacy), ("older", qualification)):
                    conn.execute("""INSERT INTO assessments(version,job_id,state,input,result)
                                    VALUES (%s,'opening','complete',%s,%s)""",
                                 (version, Jsonb({"posting": {"url": url}}), Jsonb(result)))

    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        saved = {row["version"]: row["result"] for row in conn.execute("SELECT version,result FROM assessments")}
        assert saved == {"v1": {**legacy, "screening_stage": "eligibility"}, "older": qualification}


@pytest.mark.parametrize("legacy_undos", [0, 2])
def test_workspace_upgrade_uses_recorded_stage_for_legacy_rejections(unmigrated_database, monkeypatch, legacy_undos):
    version = 'a' * 64
    with monkeypatch.context() as previous:
        previous.setattr(store, 'WORKSPACE_MIGRATIONS', store.WORKSPACE_MIGRATIONS[:4])  # Through v7.
        store.migrate()
        workspace = new_workspace('user_application_history')
        with store.bind_workspace(workspace):
            insert_job('recorded-stage')
            insert_job('unknown-stage')
            with store.db() as conn:
                record_legacy_status(conn, 'recorded-stage', 'Interviewing')
                record_legacy_status(conn, 'recorded-stage', 'Rejected')
                conn.execute("UPDATE jobs SET current_version=%s WHERE id='recorded-stage'", (version,))
                for _ in range(legacy_undos):
                    record_legacy_status(conn, 'recorded-stage', 'Decided not to apply')
                    api.record_decision(conn, 'recorded-stage', version, 'skip', 'review', '',
                                        {'previous_status': 'Rejected'})
                    record_legacy_status(conn, 'recorded-stage', 'Rejected')
                    api.record_decision(conn, 'recorded-stage', version, 'undo', 'review', '', {})
                record_legacy_status(conn, 'recorded-stage', 'Decided not to apply')
                skipped = api.record_decision(conn, 'recorded-stage', version, 'skip', 'review', '',
                                              {'previous_status': 'Rejected'})
                record_legacy_status(conn, 'unknown-stage', 'Rejected')

    assert store.migrate() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        assert conn.execute("""SELECT job_id, closed_at_stage FROM application_events
            WHERE status='Rejected' ORDER BY job_id, id""").fetchall() == [
            *[{'job_id': 'recorded-stage', 'closed_at_stage': 'Interviewing'}] * (legacy_undos + 1),
            {'job_id': 'unknown-stage', 'closed_at_stage': None},
        ]
    with store.bind_workspace(workspace):
        assert api.undo('recorded-stage', api.UndoRequest(version=version, decision_id=skipped)) == {'undone': True}
        restored = api.detail('recorded-stage')
        assert (restored['status'], restored['closed_at_stage']) == ('Rejected', 'Interviewing')


def test_older_api_leaves_pending_invite_for_the_new_schema_release(disposable_database, token, monkeypatch, tmp_path):
    new_workspace('user_existing')
    store.allow_workspace_email('late@example.test')
    change = tmp_path / 'add_reviewed_at.sql'
    change.write_text('ALTER TABLE jobs ADD COLUMN reviewed_at timestamptz')
    next_version = (*store.WORKSPACE_MIGRATIONS, change)
    invitation = token('user_late', 'late@example.test')

    with TestClient(api.app) as old_api:
        with monkeypatch.context() as release:
            release.setattr(store, 'WORKSPACE_MIGRATIONS', next_version)
            assert store.migrate() == 1
        with pytest.raises(RuntimeError, match="newer Rolewatch release"):
            store.migrate()
        with pytest.raises(RuntimeError, match="newer Rolewatch release"):
            store.require_database_schema(local=False)
        assert old_api.get('/api/profile', headers=invitation).status_code == 503
        assert store.workspace_id_for_subject('user_late') is None

    monkeypatch.setattr(store, 'WORKSPACE_MIGRATIONS', next_version)
    with TestClient(api.app) as new_api:
        assert new_api.get('/api/profile', headers=invitation).status_code == 200
    with workspace_scope('user_late'), store.db() as conn:
        assert conn.execute('SELECT reviewed_at FROM jobs').fetchall() == []


def test_hosted_migration_commits_each_workspace_before_the_next(disposable_database, monkeypatch, tmp_path):
    first, second = sorted([new_workspace('user_first'), new_workspace('user_second')])
    change = tmp_path / 'new.sql'
    change.write_text('ALTER TABLE jobs ADD COLUMN reviewed_at timestamptz')
    monkeypatch.setattr(store, 'WORKSPACE_MIGRATIONS', (*store.WORKSPACE_MIGRATIONS, change))
    migrate = store._migrate_workspace

    def check_before_next_upgrade(conn):
        if conn.execute('SELECT current_schema() AS schema').fetchone()['schema'] == store._workspace_schema(second):
            with store.bind_workspace(first), store.db() as observer:
                assert store._workspace_schema_version(observer) == store.workspace_schema_version()
        return migrate(conn)

    monkeypatch.setattr(store, '_migrate_workspace', check_before_next_upgrade)
    assert store.migrate() == 2


def test_failed_first_workspace_migration_keeps_previous_release_usable(disposable_database, token, monkeypatch, tmp_path):
    workspace = new_workspace('user_failed_migration')
    store.allow_workspace_email('pending@example.test')
    assert store.migrate() == 0
    change = tmp_path / 'failed.sql'
    change.write_text('ALTER TABLE jobs ADD COLUMN migration_column int; SELECT 1 / 0')

    control_change = tmp_path / 'control_change.sql'
    control_change.write_text('ALTER TABLE rolewatch_control.workspaces ADD COLUMN migration_column int')

    with monkeypatch.context() as candidate:
        candidate.setattr(store, 'CONTROL_MIGRATIONS', (*store.CONTROL_MIGRATIONS, control_change))
        candidate.setattr(store, 'WORKSPACE_MIGRATIONS', (*store.WORKSPACE_MIGRATIONS, change))
        with pytest.raises(RuntimeError, match="Rolewatch database needs an upgrade"):
            store.allow_workspace_email('during_upgrade@example.test')
        with pytest.raises(DivisionByZero):
            store.migrate()
    with store.bind_workspace(workspace), store.db() as conn:
        assert store.control_schema_ready(conn)
        assert conn.execute("""SELECT 1 FROM pg_attribute WHERE
            attrelid='rolewatch_control.workspaces'::regclass AND attname='migration_column'""").fetchone() is None
        assert store._workspace_schema_version(conn) == store.workspace_schema_version()
        assert conn.execute(
            "SELECT 1 FROM pg_attribute WHERE attrelid='jobs'::regclass AND attname='migration_column'"
        ).fetchone() is None

    assert store.migrate() == 0
    with TestClient(api.app) as previous_api:
        invitation = token('user_pending', 'pending@example.test')
        assert previous_api.get('/api/session', headers=invitation).status_code == 200


def test_assessment_input_retirement_is_batched_and_scoped_to_the_workspace(disposable_database, monkeypatch):
    alice, bob = [new_workspace(subject) for subject in ("user_alice", "user_bob")]
    states = {"cancelled": "cancelled", "superseded": "superseded",
              "v1": "cancelled", "complete": "complete", "waiting": "review"}
    for workspace in (alice, bob):
        with store.bind_workspace(workspace):
            insert_job("opening")
            with store.db() as conn:
                for version, state in states.items():
                    conn.execute("""INSERT INTO assessments(version,job_id,state,input)
                                    VALUES (%s,'opening',%s,'{}')""", (version, state))
                conn.execute("""UPDATE assessments SET result='{"outcome":"strong"}' WHERE version='complete'""")

    monkeypatch.setattr(worker, "ASSESSMENT_INPUT_RETIRE_BATCH_SIZE", 1)
    state = worker.WorkerState()
    with store.bind_workspace(alice), store.db() as conn:
        for batch, retired in enumerate((["cancelled"], ["cancelled", "superseded"], ["cancelled", "superseded"])):
            worker.maintain_workspace(state, batch * 30)
            rows = conn.execute("SELECT version FROM assessments WHERE input IS NULL ORDER BY version")
            assert [row["version"] for row in rows] == retired
        assert conn.execute("SELECT result FROM assessments WHERE version='complete'").fetchone() == {
            "result": {"outcome": "strong"},
        }
    with store.bind_workspace(bob), store.db() as conn:
        assert not conn.execute("SELECT 1 FROM assessments WHERE input IS NULL").fetchone()


def test_pilot_rejects_unauthenticated_requests(pilot_client, token):
    assert pilot_client.get('/api/health').status_code == 200
    assert pilot_client.get('/api/profile').status_code == 401
    assert pilot_client.get('/api/profile', headers={'X-WorkOS-User': 'user_alice'}).status_code == 401
    assert pilot_client.post('/api/onboarding/dismiss').status_code == 401
    assert pilot_client.get('/api/profile', headers=token()).status_code == 403


def test_invite_is_consumed_by_the_verified_subject(pilot_client, token):
    store.allow_workspace_email('ALICE@example.test')
    assert pilot_client.get('/api/profile', headers=token(email_verified=False)).status_code == 403
    alice = token()
    assert pilot_client.get('/api/profile', headers=alice).status_code == 200
    assert pilot_client.put('/api/profile', headers=alice, json={'facts': [], 'languages': ['pt']}).status_code == 200
    assert pilot_client.get('/api/profile', headers=token('user_impostor')).status_code == 403
    assert store.workspace_id_for_subject('user_impostor') is None
    changed_email = token(email='changed@example.test', aud='rolewatch-api')
    assert pilot_client.get('/api/profile', headers=changed_email).json()['languages'] == ['pt']


@pytest.fixture
def pilot_accounts(pilot_client, token):
    alice = token()
    bob = token('user_bob', 'bob@example.test')
    for email, headers in [('alice@example.test', alice), ('bob@example.test', bob)]:
        store.allow_workspace_email(email)
        assert pilot_client.get('/api/profile', headers=headers).status_code == 200
    return alice, bob


def test_onboarding_profile_flow(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    for _ in range(2):
        assert pilot_client.post('/api/onboarding/dismiss', headers=alice).status_code == 200
    assert pilot_client.get('/api/runs/latest?include_onboarding=true', headers=alice).json()['onboarding']['hidden']
    assert 'onboarding_hidden' not in pilot_client.get('/api/profile', headers=alice).json()
    assert pilot_client.get('/api/profile', headers=bob).json()['languages'] == []
    profile = {'facts': [{'id': 'skill-manual-rust', 'text': 'Skill: Rust'}], 'languages': [],
               'missing_skills': ['Python', 'python', 'RUST']}
    assert pilot_client.put('/api/profile', headers=alice, json=profile).json()['missing_skills'] == ['Python']
    assert not pilot_client.get('/api/profile', headers=bob).json().get('missing_skills')
    assert not pilot_client.get('/api/runs/latest?include_onboarding=true', headers=bob).json()['onboarding']['hidden']


def test_company_watch_block_isolation(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    watched = pilot_client.post('/api/companies/watch', headers=alice,
                          json={'name': 'Example', 'url': 'https://jobs.lever.co/example'}).json()
    assert watched['url'] == 'https://api.lever.co/v0/postings/example'
    assert pilot_client.get('/api/criteria', headers=alice).json()['preferred_employers'] == []
    assert pilot_client.get('/api/criteria', headers=bob).json()['preferred_employers'] == []
    assert pilot_client.put('/api/companies/block', headers=alice, json={'name': 'Example', 'blocked': True}).status_code == 200
    assert pilot_client.get('/api/companies', headers=alice).json()['blocked'] == ['example']
    assert all(row['id'] != watched['id'] for row in pilot_client.get('/api/companies', headers=bob).json()['watched'])
    assert pilot_client.get('/api/companies', headers=bob).json()['blocked'] == []
    assert pilot_client.delete(f"/api/sources/{watched['id']}", headers=alice).status_code == 200
    assert all(row['id'] != watched['id'] for row in pilot_client.get('/api/companies', headers=alice).json()['watched'])
    assert pilot_client.put('/api/companies/block', headers=alice, json={'name': 'example', 'blocked': False}).status_code == 200
    assert pilot_client.get('/api/companies', headers=alice).json()['blocked'] == []


def test_job_application_isolation(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    for subject, target_level in (('user_alice', 'senior'), ('user_bob', 'mid')):
        with workspace_scope(subject):
            insert_job('same-opening')
            with store.db() as conn:
                store.save_profile(conn, {**store.profile_data(conn), 'criteria': {'target_levels': [target_level]}})
                conn.execute("""INSERT INTO assessments(version,job_id,state,input,result)
                             VALUES ('v1','same-opening','complete','{}',%s)""",
                             (Jsonb({'role_level': {'level': 'senior', 'quote': 'Senior role.'}}),))
            if subject == 'user_alice':
                insert_job('alice-only')
    assert pilot_client.get('/api/jobs/same-opening', headers=alice).json()['role_level']['matches_target'] is True
    assert pilot_client.get('/api/jobs/same-opening', headers=bob).json()['role_level']['matches_target'] is False
    assert pilot_client.get('/api/jobs/alice-only', headers=bob).status_code == 404
    version = 'a' * 64
    with workspace_scope('user_alice'), store.db() as conn:
        conn.execute("UPDATE jobs SET current_version=%s WHERE id='alice-only'", (version,))
        conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,'alice-only','complete','{}',%s)",
                     (version, Jsonb({'outcome': 'needs_review', 'profile_question': {
                         'experience': 'maintaining APIs', 'fact_id': 'experience-api', 'quote': 'API maintenance required.',
                     }})))
        store.record_presence(conn, 'alice-source', ['alice-only'])
    assert pilot_client.post('/api/jobs/alice-only/review', headers=bob,
                             json={'decision': 'yes', 'version': version}).status_code == 409
    assert pilot_client.get('/api/jobs/alice-only', headers=alice).json()['profile_question']
    assert pilot_client.put('/api/jobs/alice-only/application', headers=bob, json={'status': 'Stage unknown'}).status_code == 404
    for subject, headers, status in [('user_alice', alice, 'Submitted'), ('user_bob', bob, 'Stage unknown')]:
        assert pilot_client.put('/api/jobs/same-opening/application', headers=headers, json={'status': status}).status_code == 200
        with workspace_scope(subject), store.db() as conn:
            assert conn.execute('SELECT status FROM application_events').fetchall() == [{'status': status}]
            store.record_presence(conn, 'shared-source', ['same-opening'])
            if subject == 'user_alice':
                store.record_absences(conn, 'shared-source')
    detail = pilot_client.get('/api/jobs/same-opening', headers=alice).json()
    assert (detail['status'], detail['posting_status']) == ('Submitted', 'Closed')
    assert pilot_client.get('/api/jobs/same-opening', headers=bob).json()['posting_status'] is None
    assert pilot_client.put('/api/jobs/alice-only/application', headers=alice, json={'status': 'Submitted'}).status_code == 200
    counts = '/api/jobs/metadata?scope=queues'
    assert pilot_client.get(counts).status_code == 401
    assert pilot_client.get(counts, headers=alice).json()['totals']['applications'] == 2
    assert pilot_client.get(counts, headers=bob).json()['totals']['applications'] == 1
    assert pilot_client.get('/api/stats/applications').status_code == 401
    assert pilot_client.get('/api/stats/skills').status_code == 401
    assert pilot_client.post('/api/stats/skills').status_code == 401
    for headers, total in ((alice, 2), (bob, 1)):
        assert pilot_client.get('/api/stats/applications', headers=headers).json()['applications'] == total
        assert pilot_client.get('/api/stats/skills', headers=headers).json()['all']['applications'] == total


def test_schedule_crud(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    assert pilot_client.put('/api/schedule', headers=alice, json={'mode': 'daily', 'times': ['09:00']}).status_code == 200
    assert pilot_client.get('/api/schedule', headers=alice).json() == {'mode': 'daily', 'times': ['09:00'], 'timezone': 'UTC'}
    weekly = {'mode': 'weekly', 'timezone': 'Europe/Lisbon', 'weekdays': [0, 2], 'times': ['14:45']}
    assert pilot_client.put('/api/schedule', headers=alice, json=weekly).json() == weekly
    assert pilot_client.put('/api/profile', headers=alice, json={'facts': [], 'languages': ['pt']}).status_code == 200
    assert pilot_client.get('/api/schedule', headers=alice).json() == weekly
    assert pilot_client.get('/api/schedule', headers=bob).json() == {'mode': 'daily', 'times': [], 'timezone': None}
    with workspace_scope('user_alice'), store.db() as conn:
        anchor = store.search_rule(conn)['anchor']
    assert pilot_client.put('/api/schedule', headers=alice, json=weekly).json() == weekly
    with workspace_scope('user_alice'), store.db() as conn:
        assert store.search_rule(conn)['anchor'] == anchor
    assert pilot_client.put('/api/schedule', headers=alice, json={'mode': 'daily', 'times': []}).json() == {'mode': 'daily', 'times': [], 'timezone': 'Europe/Lisbon'}
    with workspace_scope('user_alice'), store.db() as conn:
        rule = store.search_rule(conn)
        assert rule['mode'] == 'daily' and rule['times'] == []


def test_onboarding_reflects_saved_profile_and_search_preferences(disposable_database):
    workspace_id = new_workspace('user_new')
    with store.bind_workspace(workspace_id):
        defaults = api.get_criteria()
        assert defaults['titles'] == defaults['skills'] == []
        assert api.latest_run(include_onboarding=True)['onboarding'] == {
            'brief_saved': False, 'has_evidence': False, 'search_completed': False, 'hidden': False,
        }
        api.update_criteria(api.SearchCriteria(**{**defaults, 'residence': 'PT', 'salary_minimum': 60000, 'skills': ['Build production pipelines']}))
        assert api.latest_run(include_onboarding=True)['onboarding']['brief_saved']
        api.update_profile(api.Profile(facts=[{'id': 'manual-python', 'text': 'Built production pipelines.'}], languages=[]))
        assert api.latest_run(include_onboarding=True)['onboarding']['has_evidence']


@pytest.mark.parametrize('finished_state', ['complete', 'partial'])
def test_onboarding_uses_saved_profile_and_discovery_history(disposable_database, finished_state):
    workspace_id = new_workspace('user_new')

    def overview():
        return api.latest_run(include_onboarding=True)

    def add_run(kind, state, sources=()):
        with store.db() as conn:
            run_id = store.enqueue_run(conn, kind)
            conn.execute("""
                UPDATE runs SET state=%s,sources=%s,
                    finished_at=CASE WHEN %s IN ('complete','partial','error') THEN now() END
                WHERE id=%s
            """, (state, Jsonb(list(sources)), state, run_id))

    with store.bind_workspace(workspace_id):
        defaults = api.get_criteria()
        api.update_criteria(api.SearchCriteria(**{**defaults, 'residence': 'PT', 'salary_minimum': 60000, 'skills': ['Build production pipelines']}))
        api.update_profile(api.Profile(facts=[{'id': 'manual-python', 'text': 'Built production pipelines.'}], languages=[]))
        checked = {'id': 'hn:jobs', 'state': 'ok', 'seen': 0}
        failed = {'id': 'hn:jobs', 'state': 'error'}
        bookkeeping = [{'id': 'agent:done', 'state': 'ok'}, {'id': 'agent:step:02', 'state': 'ok', 'inspected': 1}]
        for state, sources in [('queued', []), ('error', [checked]), ('partial', [failed, *bookkeeping])]:
            add_run('search', state, sources)
            assert not overview()['onboarding']['search_completed']
        add_run('live', 'complete', [checked])
        assert not overview()['onboarding']['search_completed']
        add_run('search', finished_state, [checked, *bookkeeping])
        add_run('search', 'error')
        for _ in range(51):
            add_run('live', 'complete')
        summary = overview()
        assert summary['latest']['phase'] == 'ready'
        assert summary['latest_search']['phase'] == 'error'
        assert summary['onboarding']['search_completed']
        assert summary['onboarding']['hidden']
        api.update_profile(api.Profile(facts=[], languages=[]))
        assert overview()['onboarding']['hidden']


def test_worker_requires_migration_before_dispatching(unmigrated_database):
    with store.db() as conn:
        conn.execute("""CREATE SCHEMA rolewatch_control;
            CREATE TABLE rolewatch_control.workspaces (id uuid PRIMARY KEY, auth_subject text NOT NULL UNIQUE)""")
    with pytest.raises(RuntimeError, match="Run python -m rolewatch.pilot migrate"):
        worker.main()


def test_pilot_worker_schedules_each_workspace_and_continues_after_a_bad_one(disposable_database, monkeypatch):
    from datetime import datetime
    from functools import partial
    from zoneinfo import ZoneInfo

    for subject, zone in [('user_alice', 'Invalid/Zone'), ('user_bob', 'America/Sao_Paulo')]:
        with store.bind_workspace(new_workspace(subject)), store.db() as conn:
            conn.execute("UPDATE profile SET data=jsonb_set(data, '{search_schedule}', %s)",
                         (Jsonb({'mode': 'daily', 'timezone': zone, 'times': ['08:30']}),))
            store.save_profile(conn, {"facts": [], "languages": [], "criteria": {
                "residence": "BR", "salary_minimum": 80000, "skills": ["Build data pipelines"],
            }})
    monkeypatch.setattr(worker, 'work_once', lambda *_, **__: False)
    slot = datetime(2026, 12, 1, 8, 30, tzinfo=ZoneInfo('America/Sao_Paulo'))
    monkeypatch.setattr(worker, 'check_schedule', partial(worker.check_schedule, now=slot))
    period = 0
    monkeypatch.setattr(worker, "schedule_check_period", lambda: period)
    with (ThreadPoolExecutor(max_workers=2) as pool,
          ThreadPoolExecutor(max_workers=2) as workspaces):
        dispatcher = worker.WorkspaceDispatcher(pool, workspaces)
        for turn in dispatcher.dispatch(tick=0):
            turn.result(timeout=8)
        with workspace_scope('user_bob'), store.db() as conn:
            assert conn.execute('SELECT kind FROM runs').fetchall() == [{'kind': 'search'}]
        with workspace_scope('user_alice'), store.db() as conn:
            assert not conn.execute('SELECT 1 FROM runs').fetchone()
            conn.execute("UPDATE profile SET data=jsonb_set(data, '{search_schedule}', %s)",
                         (Jsonb({'mode': 'daily', 'timezone': 'America/Sao_Paulo', 'times': ['08:30']}),))
        period += 1
        for turn in dispatcher.dispatch(tick=31):
            turn.result(timeout=8)
        with workspace_scope('user_alice'), store.db() as conn:
            assert conn.execute('SELECT kind FROM runs').fetchall() == [{'kind': 'search'}]


def test_worker_exits_on_unexpected_schedule_failure(disposable_database, token, monkeypatch):
    new_workspace("user_scheduler")

    def fail_schedule():
        raise RuntimeError("Schedule database read failed")

    monkeypatch.setattr(worker, "check_schedule", fail_schedule)
    monkeypatch.setattr(worker, "work_once", lambda _: pytest.fail("Worker continued after a failed schedule pass"))
    with pytest.raises(RuntimeError, match="Schedule database read failed"):
        worker.main()


def test_worker_recovers_both_turns_after_settling_in_flight_calls(disposable_database, token, monkeypatch):
    from threading import Event

    active = new_workspace("user_active")
    failing = new_workspace("user_failed")
    runs = {}
    for workspace_id in (active, failing):
        with store.bind_workspace(workspace_id), store.db() as conn:
            runs[workspace_id] = store.enqueue_run(conn, "live")
            conn.execute("UPDATE runs SET start_deadline=now()+interval '1 minute'")

    calling, release, settled = Event(), Event(), Event()
    work_once = worker.work_once

    def fail_one_turn(pool):
        if store.current_workspace_id() == active:
            return work_once(pool)
        assert calling.wait(5)
        with store.db() as conn:
            claimed, _ = screening_runs.claim_work(conn)
            assert claimed["id"] == runs[failing]
            conn.execute("UPDATE runs SET start_deadline=now()-interval '1 minute'")
        raise RuntimeError("Workspace turn failed")

    def process_run(run):
        call = reserve_call("openai", Decimal("0.05"))
        calling.set()
        while not release.wait(0.02):
            try:
                with store.db() as conn:
                    store.check_run_cancelled(conn, run["id"])
            except CancelledError:
                record_usage(call, estimated_dollars=Decimal("0.03"))
                with pytest.raises(CancelledError):
                    reserve_call("openai", Decimal("0.05"))
                settled.set()
                raise

    monkeypatch.setattr(worker, "work_once", fail_one_turn)
    monkeypatch.setattr(worker, "process_run", process_run)
    with ThreadPoolExecutor(max_workers=1) as launcher:
        failed = launcher.submit(worker.main)
        try:
            with pytest.raises(RuntimeError, match="Workspace turn failed"):
                failed.result(timeout=5)
        finally:
            release.set()

    assert settled.is_set()
    with store.bind_workspace(active), store.db() as conn:
        usage = conn.execute("""SELECT calls, reserved_dollars, openai_estimated_dollars
            FROM rolewatch_control.provider_usage WHERE workspace_id=%s""", (active,)).fetchone()
        assert usage == {"calls": 1, "reserved_dollars": 0, "openai_estimated_dollars": Decimal("0.03")}

    resumed = []
    monkeypatch.setattr(worker, "work_once", work_once)
    monkeypatch.setattr(worker, "process_run", lambda run: resumed.append(run["id"]))
    with store.worker_ownership(), ThreadPoolExecutor(max_workers=2) as pool:
        for turn in worker.WorkspaceDispatcher(pool, pool).dispatch(0):
            assert turn.result(timeout=5)
    assert set(resumed) == set(runs.values())


def test_due_workspace_enters_the_queue_while_both_worker_slots_are_busy(disposable_database, monkeypatch):
    from concurrent.futures import Future
    from datetime import datetime, timedelta, timezone

    busy_a, busy_b, ordinary, scheduled = sorted(new_workspace(f"user_{index}") for index in range(4))
    slot = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=2)
    with store.bind_workspace(scheduled), store.db() as conn:
        store.save_profile(conn, {"facts": [], "criteria": {"residence": "BR", "skills": ["Build data pipelines"]}})
        conn.execute("UPDATE profile SET data=jsonb_set(data, '{search_schedule}', %s)",
                     (Jsonb({"mode": "daily", "times": [slot.strftime("%H:%M")], "timezone": "UTC"}),))

    now = slot - timedelta(seconds=1)
    poll = worker.check_schedule
    monkeypatch.setattr(worker, "check_schedule", lambda **kwargs: poll(now=now, **kwargs))
    monkeypatch.setattr(worker, "schedule_check_period", lambda: int(now.timestamp()) // 5)
    monkeypatch.setattr(worker, "workspace_turn", lambda workspace_id, *_: workspace_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        dispatcher = worker.WorkspaceDispatcher(pool, pool)
        first, second = Future(), Future()
        dispatcher.active.update({busy_a: first, busy_b: second})
        dispatcher.last = busy_b
        assert dispatcher.dispatch(0) == (first, second)
        with store.bind_workspace(scheduled), store.db() as conn:
            assert not conn.execute("SELECT 1 FROM runs").fetchone()

        now = slot
        assert dispatcher.dispatch(1) == (first, second)
        with store.bind_workspace(scheduled), store.db() as conn:
            assert conn.execute("SELECT state FROM runs").fetchall() == [{"state": "queued"}]

        first.set_result(False)
        still_busy, next_turn = dispatcher.dispatch(2)
        assert still_busy is second
        assert next_turn.result(timeout=4) == scheduled
        assert ordinary not in dispatcher.active


def test_final_attempt_does_not_block_other_workspaces(disposable_database, monkeypatch):
    from threading import Event

    from tests.search_fixtures import POSTING

    slow, final, waiting = sorted(new_workspace(f"user_{name}") for name in ("slow", "final", "waiting"))
    with store.bind_workspace(slow), store.db() as conn:
        slow_run = store.enqueue_run(conn, "live")
    with store.bind_workspace(final), store.db() as conn:
        run = store.enqueue_run(conn, "live")
        assert store.version_posting(conn, POSTING, {"facts": [], "languages": []}, run)
        store.record_presence(conn, "final-retry", [store.posting_id(POSTING)])
        screening_runs.settle_run(conn, run, collected=True)
        conn.execute("UPDATE assessments SET attempts=%s", (screening_runs.MAX_ATTEMPTS - 1,))
    with store.bind_workspace(waiting), store.db() as conn:
        waiting_run = store.enqueue_run(conn, "live")

    started, release = Event(), Event()
    processed = []

    def process_run(run):
        if run["id"] == slow_run:
            started.set()
            assert release.wait(15)
        processed.append(run["id"])

    monkeypatch.setattr(worker, "process_run", process_run)
    monkeypatch.setattr(worker, "process_assessment", lambda *_: None)
    with (ThreadPoolExecutor(max_workers=4) as assessments,
          ThreadPoolExecutor(max_workers=2) as workspaces):
        dispatcher = worker.WorkspaceDispatcher(assessments, workspaces)
        slow_turn, final_turn = dispatcher.dispatch(tick=0)
        try:
            assert started.wait(4)
            assert final_turn.result(timeout=4)
            with store.bind_workspace(final), store.db() as conn:
                assert conn.execute("SELECT attempts FROM assessments").fetchone()["attempts"] == screening_runs.MAX_ATTEMPTS
            active_turn, waiting_turn = dispatcher.dispatch(tick=1)
            assert active_turn is slow_turn
            assert waiting_turn.result(timeout=4)
            assert processed == [waiting_run]
            assert not slow_turn.done()
        finally:
            release.set()
            slow_turn.result(timeout=4)


def test_v7_removes_demo_data_and_keeps_imported_history(unmigrated_database, local_workspace, monkeypatch):
    from tests.search_fixtures import POSTING

    pending_id = store.posting_id(POSTING)

    with monkeypatch.context() as previous:
        previous.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:3])  # Through v6.
        store.migrate(provision_local=True)
    with store.db() as conn:
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            conn.execute(sql.SQL("CREATE TABLE {} (thread_id text)").format(sql.Identifier(table)))
        conn.execute("INSERT INTO screening_usage VALUES (CURRENT_DATE, 3)")
        links_run = insert_legacy_run(conn, "links")
        demo_run = insert_legacy_run(conn, "demo")
        search_run = insert_legacy_run(conn, "search")
        conn.execute("UPDATE runs SET state='complete',finished_at=now() WHERE id=%s", (search_run,))
        profile = store.profile_data(conn)
        posting = {**POSTING, "workplace": None, "location_evidence": POSTING["location"], "location_scope": "unknown"}
        material = {key: value for key, value in posting.items() if key != "raw"}
        screened_profile = store.screening_profile(profile)
        model_version = store.assessment_version(material, screened_profile, store.POLICY)
        manual_version = store.digest([material, screened_profile, store.POLICY, "manual", ""])
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
            VALUES (%s,%s,%s,%s,%s,%s)""",
                     (pending_id, posting["title"], posting["company"], posting["url"], manual_version, Jsonb(posting)))
        conn.execute("""INSERT INTO assessments(version,job_id,run_id,state,input) VALUES (%s,%s,%s,'review',%s)""",
                     (manual_version, pending_id, search_run, Jsonb({"posting": material, "profile": screened_profile,
                                                                    "policy": store.POLICY, "mode": "manual"})))
        conn.execute("INSERT INTO checkpoint_blobs VALUES (%s)", (manual_version,))
        history_version, demo_version = "a" * 64, "b" * 64
        for job_id, version, run, posting, mode in (
            ("imported", history_version, links_run, {"tracker_import": True}, "model"),
            ("fixture", demo_version, demo_run, {"raw": {"demo": True}}, "fixture"),
        ):
            conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,next_action)
                VALUES (%s,'Engineer','Example','https://example.test/job',%s,%s,'Follow up')""",
                         (job_id, version, Jsonb(posting)))
            conn.execute("""INSERT INTO assessments(version,job_id,run_id,state,input,result)
                VALUES (%s,%s,%s,'review',%s,'{"outcome":"needs_review"}')""",
                         (version, job_id, run, Jsonb({"mode": mode})))
            conn.execute("INSERT INTO checkpoint_blobs VALUES (%s)", (version,))
        record_legacy_status(conn, "imported", "Incomplete")
        record_legacy_status(conn, "imported", "Unknown")
        record_legacy_status(conn, "imported", "Decided not to apply")
        skipped = api.record_decision(conn, "imported", history_version, "skip", "review", "",
                                      {"previous_status": "Unknown"})
        record_legacy_status(conn, "fixture", "Submitted")
        conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES ('fixture','fixture-board')")
        conn.execute("INSERT INTO run_postings VALUES (%s,'fixture','new')", (demo_run,))
        conn.execute("""INSERT INTO decision_feedback(job_id,version,action,source)
                        VALUES ('fixture',%s,'skip','review')""", (demo_version,))
        conn.execute("INSERT INTO known_jobs VALUES ('imported')")

    with monkeypatch.context() as previous:
        previous.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:4])  # Through v7.
        store.migrate(provision_local=True)
        with store.db() as conn:
            assert conn.execute("SELECT thread_id FROM checkpoint_blobs").fetchall() == [{"thread_id": history_version}]

    store.migrate(provision_local=True)
    with store.db() as conn:
        assert conn.execute("SELECT used,preferred_attempts FROM screening_usage").fetchone() == {
            "used": 3, "preferred_attempts": 0,
        }
        assert conn.execute("SELECT to_regclass('known_jobs') AS table_name").fetchone()["table_name"] is None
        assert {row["id"] for row in conn.execute("SELECT id FROM jobs")} == {"imported", pending_id}
        assert [row["status"] for row in conn.execute("SELECT status FROM application_events ORDER BY id")] == [
            "Stage unknown", "Stage unknown", "Decided not to apply",
        ]
        current = conn.execute("""SELECT a.version,a.state FROM assessments a
            JOIN jobs j ON j.current_version=a.version WHERE j.id=%s""", (pending_id,)).fetchone()
        assert current == {"version": model_version, "state": "queued"}
        assert conn.execute("SELECT run_id FROM assessments WHERE version=%s", (history_version,)).fetchone() == {
            "run_id": links_run,
        }
        assert conn.execute("SELECT kind,state FROM runs ORDER BY kind").fetchall() == [
            {"kind": "links", "state": "partial"}, {"kind": "search", "state": "screening"},
        ]
        conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"plausible","reviewed_by_user":true}'
                        WHERE version=%s""", (model_version,))
        refresh = store.enqueue_run(conn, "live")
        assert not store.version_posting(conn, POSTING, profile, refresh)

    with TestClient(api.app) as client:
        assert {run["kind"] for run in client.get("/api/runs").json()} == {"search", "live"}
        assert client.get("/api/jobs/fixture").status_code == 404
        response = client.post("/api/jobs/imported/undo", json={"version": history_version, "decision_id": skipped})
        assert response.status_code == 200
        saved, = client.get("/api/jobs/browse", params={"queue": "applications", "status": "Stage unknown"}).json()["jobs"]
        assert saved["id"] == "imported" and saved["next_action"] == "Follow up"
        assert client.put("/api/jobs/imported/application",
                          json={"status": "Submitted", "expected_status": "Stage unknown"}).status_code == 200


def test_v19_locks_writers_before_checking_pending_pay_and_migrates_on_retry(unmigrated_database, local_workspace, monkeypatch):
    from rolewatch.graph import facts_gate
    from tests.search_fixtures import POSTING

    with monkeypatch.context() as previous:
        previous.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:15])  # Through v18.
        store.migrate(provision_local=True)
    profile = {"criteria": {"salary_minimum": 90_000}}
    posting = {**POSTING, "salary": "USD 85,000 a year", "salary_usd_max": 85_000}
    del posting["salary_cap"]
    job_id = store.posting_id(posting)
    with store.db() as conn:
        store.save_profile(conn, profile)
        legacy_screening_profile = {"criteria": {**profile["criteria"], "pay_currency": "USD"}}
        version = store.assessment_version(posting, legacy_screening_profile, store.POLICY)
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                        VALUES (%s,%s,%s,%s,%s,%s)""",
                     (job_id, posting["title"], posting["company"], posting["url"], version, Jsonb(posting)))
        store.queue_assessment(conn, version, job_id, insert_legacy_run(conn, "search"),
                               {"posting": posting, "profile": legacy_screening_profile, "policy": store.POLICY})
        assessment = conn.execute("SELECT version,input FROM assessments WHERE job_id=%s", (job_id,)).fetchone()
        conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES (%s,'test-board')", (job_id,))
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
            VALUES ('undisclosed','Engineer','Example','https://example.test','v1','{"salary_usd_max":null}','Decided not to apply'),
                   ('structured','Engineer','Example','https://example.test','v1',
                    '{"salary_usd_max":85000,"salary_cap":{"currency":"CAD","annual_maximum":140000}}','Not applied yet')""")

    # An existing queued assessment would raise before either lock if the check ran first.
    for lock in ("SELECT 1 FROM profile FOR UPDATE", "SELECT id FROM jobs WHERE id='undisclosed' FOR UPDATE"):
        with store.db() as writer:
            writer.execute(lock)
            with pytest.raises(LockNotAvailable), store.db() as migration:
                migration.execute("SET LOCAL lock_timeout='100ms'")
                store._migrate_workspace(migration)
    with pytest.raises(RaiseException, match="Finish legacy pay assessments"):
        store.migrate(provision_local=True)
    with store.db() as conn:
        assert conn.execute("SELECT max(version) AS version FROM schema_migrations").fetchone()["version"] == 18
        conn.execute("UPDATE assessments SET state='complete' WHERE version=%s", (assessment["version"],))
    store.migrate(provision_local=True)

    with store.db() as conn:
        jobs = {row["id"]: row["posting"] for row in conn.execute("SELECT id,posting FROM jobs")}
        assert all("salary_usd_max" not in posting for posting in jobs.values())
        assert jobs["undisclosed"] == {"salary_cap": None}
        assert jobs["structured"]["salary_cap"] == {"currency": "CAD", "annual_maximum": 140_000}
        assert jobs[job_id]["salary_cap"] == {"currency": "USD", "annual_maximum": 85_000}
        saved_profile = store.profile_data(conn)
        assert saved_profile["criteria"] == {**profile["criteria"], "pay_currency": "USD"}
        assert facts_gate(jobs[job_id], saved_profile)["pay_fit"] == "below_minimum"
        assert conn.execute("SELECT version,input FROM assessments").fetchone() == assessment
