from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import DivisionByZero
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql
from psycopg.types.json import Jsonb

from rolewatch import api, store, worker

def new_workspace(subject):
    email = f"{subject.removeprefix('user_')}@example.test"
    store.allow_workspace_email(email)
    return store.provision_workspace(subject, email)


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


def test_workspace_search_path_has_no_public_fallback(disposable_database):
    new_workspace('user_registered')
    with store.db() as conn:
        conn.execute('CREATE TABLE public.legacy_private_data (id int)')
    outer_url = store.database_url()
    with workspace_scope('user_registered'), store.db() as conn:
        assert conn.execute("SELECT to_regclass('legacy_private_data') AS relation").fetchone() == {'relation': None}
        assert conn.execute("SELECT 1 FROM pg_extension WHERE extname='vector'").fetchone() is None
    assert store.database_url() == outer_url
    with pytest.raises(RuntimeError, match='requires a workspace'):
        store.initialize()


def test_api_pool_reuses_connections_without_leaking_workspace(disposable_database):
    alice = new_workspace('user_alice')
    bob = new_workspace('user_bob')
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


def test_workspace_provisioning_is_atomic_on_retry(disposable_database):
    invite = ('user_same', 'same@example.test')
    store.allow_workspace_email(invite[1])
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: store.provision_workspace(*invite), range(2))
    assert first == second == store.provision_workspace(*invite)
    with workspace_scope('user_same'), store.db() as conn:
        assert conn.execute('SELECT count(*) FROM profile').fetchone()['count'] == 1
        assert conn.execute('SELECT count(*) FROM sources').fetchone()['count'] == 0


@pytest.mark.parametrize("recorded_version", [False, True])
def test_version_two_upgrades_a_workspace_and_removes_its_old_cache(token, recorded_version, monkeypatch):
    monkeypatch.setattr(store, 'WORKSPACE_MIGRATIONS', store.WORKSPACE_MIGRATIONS[:2])
    store.migrate_hosted()
    workspace = new_workspace('user_late')
    with store.bind_workspace(workspace), store.db() as conn:
        conn.execute("UPDATE profile SET data=jsonb_set(data, '{languages}', '[\"pt\"]')")
        conn.execute('CREATE TABLE experience (content text)')
        if recorded_version:
            conn.execute('UPDATE schema_migrations SET version=1')
        else:
            conn.execute('DROP TABLE schema_migrations')

    with pytest.raises(RuntimeError, match='pilot migrate'):
        store.require_hosted_schema()
    assert store.migrate_hosted() == 1
    with store.bind_workspace(workspace), store.db() as conn:
        assert conn.execute("SELECT to_regclass('experience') AS cache").fetchone()['cache'] is None
        assert store._workspace_schema_version(conn) == 2
    with TestClient(api.app) as client:
        assert client.get('/api/profile', headers=token('user_late', 'late@example.test')).json()['languages'] == ['pt']
    with store.bind_workspace(workspace):
        with PostgresSaver.from_conn_string(store.database_url()) as saver:
            worker.prepare_workspace(saver, hosted=True)
    assert store.migrate_hosted() == 0


def test_version_three_preserves_existing_watches_and_distinguishes_tracker_application_links(token, monkeypatch):
    with monkeypatch.context() as previous:
        previous.setattr(store, 'WORKSPACE_MIGRATIONS', store.WORKSPACE_MIGRATIONS[:2])
        store.migrate_hosted()
        workspace = new_workspace('user_legacy_links')
        with store.bind_workspace(workspace), store.db() as conn:
            conn.execute("""INSERT INTO sources(id,name,kind,url)
                VALUES ('old-source','Old source','lever','https://api.lever.co/v0/postings/old')""")
            for job_id, url in [('form', 'https://example.test/job/apply/123?source=board'),
                                ('description', 'https://example.test/job/123')]:
                conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
                    VALUES (%s,'Engineer','Example',%s,'v1','{"tracker_import":true}','Submitted')""",
                    (job_id, url))

    assert store.migrate_hosted() == 1
    with TestClient(api.app) as client:
        headers = token('user_legacy_links', 'legacy_links@example.test')
        assert client.get('/api/companies', headers=headers).json()['watched'][0]['id'] == 'old-source'
        form = client.get('/api/jobs/form', headers=headers).json()
        assert form['application_url'] == 'https://example.test/job/apply/123?source=board'
        assert form['posting_url'] is None and form['status'] == 'Submitted'
        description = client.get('/api/jobs/description', headers=headers).json()
        assert description['posting_url'] == 'https://example.test/job/123'
    assert store.migrate_hosted() == 0


def test_removing_a_watched_board_only_changes_the_callers_workspace(token):
    board_url = 'https://api.lever.co/v0/postings/shared'
    for subject in ('user_alice', 'user_bob'):
        with store.bind_workspace(new_workspace(subject)):
            insert_job('shared-job')
            with store.db() as conn:
                board = store.add_source(conn, 'Shared board', 'lever', board_url)
                store.record_presence(conn, board['id'], ['shared-job'])

    with TestClient(api.app) as client:
        alice = token('user_alice', 'alice@example.test')
        bob = token('user_bob', 'bob@example.test')
        assert client.delete(f"/api/sources/{board['id']}", headers=alice).status_code == 200
        assert client.get('/api/companies', headers=alice).json()['watched'] == []
        assert not client.get('/api/jobs/shared-job', headers=alice).json()['has_live_source']
        assert client.get('/api/companies', headers=bob).json()['watched'] == [board]
        assert client.get('/api/jobs/shared-job', headers=bob).json()['has_live_source']


def test_hosted_migrations_upgrade_previous_workspace_and_preserve_history(disposable_database, monkeypatch, tmp_path):
    alice = new_workspace('user_before_migrations')
    bob = new_workspace('user_second_workspace')
    with store.bind_workspace(alice):
        insert_job('existing')
        with store.db() as conn:
            store.record_status(conn, 'existing', 'Submitted')
            conn.execute('DROP TABLE IF EXISTS schema_migrations')

    change = tmp_path / 'add_reviewed_at.sql'
    change.write_text('ALTER TABLE jobs ADD COLUMN reviewed_at timestamptz')
    monkeypatch.setattr(store, 'WORKSPACE_MIGRATIONS', (*store.WORKSPACE_MIGRATIONS, change))

    with pytest.raises(RuntimeError, match='pilot migrate'):
        store.require_hosted_schema()
    from rolewatch import pilot

    monkeypatch.setenv('ROLEWATCH_AUTH_MODE', 'workos')
    monkeypatch.setattr('sys.argv', ['rolewatch.pilot', 'migrate'])
    pilot.main()
    store.require_hosted_schema()
    assert store.migrate_hosted() == 0

    charlie = new_workspace('user_after_migrations')
    for workspace in (alice, bob, charlie):
        with store.bind_workspace(workspace), store.db() as conn:
            assert conn.execute('SELECT version FROM schema_migrations ORDER BY version').fetchall() == [
                {'version': version} for version in range(2, len(store.WORKSPACE_MIGRATIONS) + 1)
            ]
            assert conn.execute('SELECT reviewed_at FROM jobs').fetchall() == (
                [{'reviewed_at': None}] if workspace == alice else []
            )
            assert conn.execute('SELECT status FROM application_events').fetchall() == (
                [{'status': 'Submitted'}] if workspace == alice else []
            )


def test_older_api_leaves_pending_invite_for_the_new_schema_release(token, monkeypatch, tmp_path):
    new_workspace('user_existing')
    store.allow_workspace_email('late@example.test')
    change = tmp_path / 'add_reviewed_at.sql'
    change.write_text('ALTER TABLE jobs ADD COLUMN reviewed_at timestamptz')
    next_version = (*store.WORKSPACE_MIGRATIONS, change)
    invitation = token('user_late', 'late@example.test')

    with TestClient(api.app) as old_api:
        with monkeypatch.context() as release:
            release.setattr(store, 'WORKSPACE_MIGRATIONS', next_version)
            assert store.migrate_hosted() == 1
        assert store.migrate_hosted() == 0  # Redeploying the older code leaves the newer target in place.
        assert old_api.get('/api/profile', headers=token('user_existing', 'existing@example.test')).status_code == 200
        assert old_api.get('/api/profile', headers=invitation).status_code == 503
        assert store.workspace_id_for_subject('user_late') is None

    monkeypatch.setattr(store, 'WORKSPACE_MIGRATIONS', next_version)
    with TestClient(api.app) as new_api:
        assert new_api.get('/api/profile', headers=invitation).status_code == 200
    with workspace_scope('user_late'), store.db() as conn:
        assert conn.execute('SELECT reviewed_at FROM jobs').fetchall() == []


def test_hosted_migration_releases_identity_lock_between_workspaces(disposable_database, monkeypatch):
    first, second = sorted([new_workspace('user_first'), new_workspace('user_second')])
    for workspace in (first, second):
        with store.bind_workspace(workspace), store.db() as conn:
            conn.execute('DROP TABLE schema_migrations')

    migrate = store._migrate_workspace

    def check_before_next_upgrade(conn):
        if conn.execute('SELECT current_schema() AS schema').fetchone()['schema'] == store._workspace_schema(second):
            with store.bind_workspace(first), store.db() as observer:
                assert observer.execute('SELECT pg_try_advisory_xact_lock(111919) AS released').fetchone()['released']
                assert store._workspace_schema_version(observer) == len(store.WORKSPACE_MIGRATIONS)
        return migrate(conn)

    monkeypatch.setattr(store, '_migrate_workspace', check_before_next_upgrade)
    assert store.migrate_hosted() == 2


def test_failed_first_workspace_migration_keeps_previous_release_usable(token, monkeypatch, tmp_path):
    workspace = new_workspace('user_failed_migration')
    store.allow_workspace_email('pending@example.test')
    assert store.migrate_hosted() == 0
    change = tmp_path / 'failed.sql'
    change.write_text('ALTER TABLE jobs ADD COLUMN migration_column int; SELECT 1 / 0')

    with monkeypatch.context() as candidate:
        candidate.setattr(store, 'WORKSPACE_MIGRATIONS', (*store.WORKSPACE_MIGRATIONS, change))
        with pytest.raises(DivisionByZero):
            store.migrate_hosted()
    with store.bind_workspace(workspace), store.db() as conn:
        assert store._workspace_schema_version(conn) == len(store.WORKSPACE_MIGRATIONS)
        assert conn.execute(
            "SELECT 1 FROM pg_attribute WHERE attrelid='jobs'::regclass AND attname='migration_column'"
        ).fetchone() is None

    assert store.migrate_hosted() == 0
    with TestClient(api.app) as previous_api:
        invitation = token('user_pending', 'pending@example.test')
        assert previous_api.get('/api/session', headers=invitation).status_code == 200


def test_assessment_threads_isolate_equal_checkpoint_ids(disposable_database, monkeypatch):
    config = {'configurable': {'thread_id': 'same-assessment', 'checkpoint_ns': ''}}

    def assess(subject, _graph):
        with PostgresSaver.from_conn_string(store.database_url()) as saver:
            saver.setup()
            assert saver.get(config) is None
            checkpoint = empty_checkpoint()
            checkpoint['channel_values']['private'] = subject
            saver.put(config, checkpoint, {'source': 'input', 'step': -1, 'parents': {}}, {})

    monkeypatch.setattr(worker, 'assess', assess)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for subject in ('user_alice', 'user_bob'):
            with store.bind_workspace(new_workspace(subject)):
                worker.assess_batch(pool, [subject], None)
    with workspace_scope('user_alice'), PostgresSaver.from_conn_string(store.database_url()) as saver:
        assert saver.get(config)['channel_values']['private'] == 'user_alice'


def test_checkpoint_cleanup_preserves_results_and_resumable_threads(disposable_database, monkeypatch):
    finished = {'finished-a', 'finished-b'}
    states = dict.fromkeys(finished | {'missing-result'}, 'complete')
    states.update({state: state for state in ('queued', 'running', 'review', 'error', 'superseded')})
    alice, bob = [new_workspace(subject) for subject in ('user_alice', 'user_bob')]
    for workspace in (alice, bob):
        with store.bind_workspace(workspace):
            insert_job('opening')
            with store.db() as conn, PostgresSaver.from_conn_string(store.database_url()) as saver:
                saver.setup()
                for version, state in states.items():
                    conn.execute(
                        """INSERT INTO assessments(version,job_id,state,input,result)
                           VALUES (%s,'opening',%s,'{}',%s)""",
                        (version, state, Jsonb({'outcome': 'strong'}) if version in finished else None),
                    )
                    config = {'configurable': {'thread_id': version, 'checkpoint_ns': ''}}
                    checkpoint = empty_checkpoint()
                    checkpoint['channel_values']['evidence'] = ['saved']
                    checkpoint['channel_versions']['evidence'] = 'v1'
                    saved = saver.put(config, checkpoint, {'source': 'input', 'step': -1, 'parents': {}},
                                      {'evidence': 'v1'})
                    saver.put_writes(saved, [('evidence', ['pending'])], 'task')

    def assert_threads(conn, expected):
        for table in ('checkpoints', 'checkpoint_blobs', 'checkpoint_writes'):
            rows = conn.execute(sql.SQL('SELECT thread_id FROM {}').format(sql.Identifier(table)))
            assert {row['thread_id'] for row in rows} == expected, table

    monkeypatch.setattr(worker, 'CHECKPOINT_PRUNE_BATCH_SIZE', 1)
    now = datetime.now(timezone.utc)
    worker_state = worker.WorkerState(now)
    with store.bind_workspace(alice):
        for tick, removed in ((0, {'finished-a'}), (30, finished), (60, finished)):
            worker.check_schedule(worker_state, now, tick)
            with store.db() as conn:
                assert_threads(conn, states.keys() - removed)
        with store.db() as conn:
            rows = conn.execute("SELECT version,result->>'outcome' AS outcome FROM assessments WHERE result IS NOT NULL")
            assert {row['version']: row['outcome'] for row in rows} == dict.fromkeys(finished, 'strong')
    with store.bind_workspace(bob), store.db() as conn:
        assert_threads(conn, states.keys())


def test_pilot_rejects_unauthenticated_requests(pilot_client, token):
    assert pilot_client.get('/api/health').status_code == 200
    assert pilot_client.get('/api/profile').status_code == 401
    assert pilot_client.get('/api/profile', headers={'X-WorkOS-User': 'user_alice'}).status_code == 401
    assert pilot_client.post('/api/onboarding/dismiss').status_code == 401
    assert pilot_client.get('/api/profile', headers=token()).status_code == 403


@pytest.mark.parametrize('claims', [
    {'client_id': 'client_other', 'aud': 'rolewatch-api'},
    {'client_id': None},
    {'iss': 'https://other.example'},
    {'wrong_signature': True},
    {'sub_type': 'agent'},
    {'expires_in': timedelta(minutes=-2)},
], ids=['wrong-client', 'no-client', 'wrong-issuer', 'wrong-signature', 'agent', 'expired'])
def test_auth_token_validation(pilot_client, token, claims):
    store.allow_workspace_email('ALICE@example.test')
    assert pilot_client.get('/api/profile', headers=token(**claims)).status_code == 401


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
    for subject in ('user_alice', 'user_bob'):
        with workspace_scope(subject):
            insert_job('same-opening')
            if subject == 'user_alice':
                insert_job('alice-only')
    assert pilot_client.get('/api/jobs/alice-only', headers=bob).status_code == 404
    assert pilot_client.put('/api/jobs/alice-only/application', headers=bob, json={'status': 'Rejected'}).status_code == 404
    for subject, headers, status in [('user_alice', alice, 'Submitted'), ('user_bob', bob, 'Interviewing')]:
        assert pilot_client.put('/api/jobs/same-opening/application', headers=headers, json={'status': status}).status_code == 200
        with workspace_scope(subject), store.db() as conn:
            assert conn.execute('SELECT status FROM application_events').fetchall() == [{'status': status}]
    assert pilot_client.get('/api/jobs/same-opening', headers=alice).json()['status'] == 'Submitted'


def test_schedule_crud(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    assert pilot_client.put('/api/schedule', headers=alice, json={'times': ['09:00']}).status_code == 200
    assert pilot_client.get('/api/schedule', headers=alice).json() == {'times': ['09:00'], 'timezone': 'UTC'}
    weekly = {'mode': 'weekly', 'timezone': 'Europe/Lisbon', 'weekdays': [0, 2], 'times': ['14:45']}
    assert pilot_client.put('/api/schedule', headers=alice, json=weekly).json() == weekly
    assert pilot_client.put('/api/profile', headers=alice, json={'facts': [], 'languages': ['pt']}).status_code == 200
    assert pilot_client.get('/api/schedule', headers=alice).json() == weekly
    assert pilot_client.get('/api/schedule', headers=bob).json() == {'times': [], 'timezone': None}
    with workspace_scope('user_alice'), store.db() as conn:
        anchor = store.search_rule(conn)['anchor']
    assert pilot_client.put('/api/schedule', headers=alice, json=weekly).json() == weekly
    with workspace_scope('user_alice'), store.db() as conn:
        assert store.search_rule(conn)['anchor'] == anchor
    assert pilot_client.put('/api/schedule', headers=alice, json={'times': []}).json() == {'times': [], 'timezone': 'Europe/Lisbon'}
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
        for kind in ['demo', 'live', 'links']:
            add_run(kind, 'complete', [checked])
        assert not overview()['onboarding']['search_completed']
        add_run('search', finished_state, [checked, *bookkeeping])
        add_run('search', 'error')
        for _ in range(51):
            add_run('links', 'complete')
        summary = overview()
        assert summary['latest']['phase'] == 'ready'
        assert summary['latest_search']['phase'] == 'error'
        assert summary['onboarding']['search_completed']
        assert summary['onboarding']['hidden']
        assert 'onboarding' not in api.latest_run(workspace='demo', include_onboarding=True)
        api.update_profile(api.Profile(facts=[], languages=[]))
        assert overview()['onboarding']['hidden']


def test_pilot_worker_schedules_each_workspace_and_continues_after_a_bad_one(disposable_database, monkeypatch):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    for subject, schedule in [('user_alice', 'bad'), ('user_bob', '08:30')]:
        with store.bind_workspace(new_workspace(subject)), store.db() as conn:
            conn.execute('UPDATE profile SET search_times=%s', ([schedule],))
            store.save_profile(conn, {"facts": [], "languages": [], "criteria": {
                "residence": "BR", "salary_minimum": 80000, "skills": ["Build data pipelines"],
            }})
    monkeypatch.setattr(worker, 'work_once', lambda _: False)
    now = datetime(2026, 12, 1, 9, tzinfo=ZoneInfo('America/Sao_Paulo'))
    with ThreadPoolExecutor(max_workers=2) as pool, ThreadPoolExecutor(max_workers=2) as workspaces:
        dispatcher = worker.PilotDispatcher(pool, workspaces, now - timedelta(hours=2))
        for turn in dispatcher.dispatch(now, tick=0):
            turn.result(timeout=8)
        with workspace_scope('user_bob'), store.db() as conn:
            assert conn.execute('SELECT kind FROM runs').fetchall() == [{'kind': 'search'}]
        with workspace_scope('user_alice'), store.db() as conn:
            assert not conn.execute('SELECT 1 FROM runs').fetchone()
            conn.execute("UPDATE profile SET search_times=ARRAY['08:00']")
        for turn in dispatcher.dispatch(now, tick=31):
            turn.result(timeout=8)
        with workspace_scope('user_alice'), store.db() as conn:
            assert conn.execute('SELECT kind FROM runs').fetchall() == [{'kind': 'search'}]


@pytest.fixture
def legacy_owner(disposable_database):
    store.initialize()
    insert_job('owner-opening')
    criteria = {
        'titles': ['Senior Data Scientist'],
        'skills': ['senior hands-on data product engineering, including production pipelines and predictive models'],
    }
    with store.db() as conn:
        database_name = conn.info.dbname
        conn.execute('CREATE TABLE baseline_samples (id int PRIMARY KEY)')
        conn.execute('INSERT INTO baseline_samples VALUES (1)')
        store.save_profile(conn, {'facts': [{'id': 'legacy', 'text': 'Existing profile'}], 'languages': ['pt'],
                                  'criteria': criteria})
        store.record_status(conn, 'owner-opening', 'Submitted')
    config = {'configurable': {'thread_id': 'owner-screening', 'checkpoint_ns': ''}}
    with PostgresSaver.from_conn_string(store.database_url()) as saver:
        saver.setup()
        checkpoint = empty_checkpoint()
        checkpoint['channel_values']['private'] = 'saved'
        saver.put(config, checkpoint, {'source': 'input', 'step': -1, 'parents': {}}, {})
    return database_name, criteria, config


def test_adopt_legacy_owner_preserves_history_and_schedule(legacy_owner):
    database_name, criteria, config = legacy_owner
    with pytest.raises(RuntimeError, match='Expected database'):
        store.adopt_legacy_workspace('user_owner', expected_database='wrong-database')
    workspace_id = store.adopt_legacy_workspace('user_owner', expected_database=database_name)
    assert store.workspace_id_for_subject('user_owner') == workspace_id
    with workspace_scope('user_owner'):
        store.initialize()
    with workspace_scope('user_owner'), store.db() as conn:
        assert store.search_rule(conn) == {'mode': 'daily', 'times': ['08:00', '19:00'], 'timezone': 'America/Sao_Paulo'}
        assert store.profile_data(conn)['facts'][0]['text'] == 'Existing profile'
        assert store.profile_data(conn)['criteria'] == criteria
        assert conn.execute("SELECT status FROM application_events").fetchone()['status'] == 'Submitted'
        assert store.record_status(conn, 'owner-opening', 'Interviewing')
        assert conn.execute('SELECT count(*) FROM application_events').fetchone()['count'] == 2
        assert conn.execute('SELECT count(*) FROM baseline_samples').fetchone()['count'] == 1
        with PostgresSaver.from_conn_string(store.database_url()) as saver:
            assert saver.get(config)['channel_values']['private'] == 'saved'

    with store.db() as conn:
        assert conn.execute("SELECT to_regclass('public.jobs') AS relation").fetchone() == {'relation': None}
    new_workspace('user_new')
    with workspace_scope('user_new'), store.db() as conn:
        assert store.search_rule(conn) is None
        assert not conn.execute("SELECT 1 FROM jobs").fetchone()


def test_adopt_refuses_an_unrelated_table_without_moving_data(disposable_database):
    store.initialize()
    with pytest.raises(RuntimeError, match='Use a dedicated database'):
        store.migrate_hosted()
    with store.db() as conn:
        database_name = conn.info.dbname
        conn.execute('CREATE TABLE public.other_app (id int)')
    with pytest.raises(RuntimeError, match='Unexpected relations'):
        store.adopt_legacy_workspace('user_owner', expected_database=database_name)
    with store.db() as conn:
        assert conn.execute('SELECT count(*) FROM public.profile').fetchone()['count'] == 1
        assert conn.execute("SELECT to_regnamespace('rolewatch_control') AS namespace").fetchone() == {'namespace': None}


def test_pilot_worker_requeues_claims_after_an_unexpected_failure(disposable_database, monkeypatch):
    from datetime import datetime, timezone

    new_workspace('user_alice')
    with workspace_scope('user_alice'), store.db() as conn:
        run_id = store.enqueue_run(conn, 'demo')

    def fail_after_claim(pool):
        with store.db() as conn:
            claimed, _ = worker.claim_work(conn)
            assert claimed['id'] == run_id
        raise RuntimeError('Temporary checkpoint failure')

    real_work = worker.work_once
    now = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=2) as pool, ThreadPoolExecutor(max_workers=2) as workspaces:
        dispatcher = worker.PilotDispatcher(pool, workspaces, now)
        monkeypatch.setattr(worker, 'work_once', fail_after_claim)
        (turn,) = dispatcher.dispatch(now, tick=0)
        assert not turn.result(timeout=8)
        assert not dispatcher.dispatch(now, tick=29)
        monkeypatch.setattr(worker, 'work_once', real_work)
        monkeypatch.setattr(worker, 'process_run', lambda run: finished.append(run['id']))
        finished = []
        (turn,) = dispatcher.dispatch(now, tick=31)
        assert turn.result(timeout=8)
        assert finished == [run_id]


def test_a_blocked_search_does_not_hold_up_the_next_workspace(disposable_database, monkeypatch):
    from datetime import datetime, timezone
    from threading import Event

    workspaces = sorted(new_workspace(f'user_{name}') for name in ('alice', 'bob', 'carol'))
    runs = []
    for workspace in workspaces:
        with store.bind_workspace(workspace), store.db() as conn:
            runs.append(store.enqueue_run(conn, 'demo'))
    slow_run, second_run, third_run = runs

    blocked, release = Event(), Event()
    completed = []

    def process_run(run):
        if run['id'] == slow_run:
            blocked.set()
            assert release.wait(15)
        else:
            completed.append(run['id'])

    monkeypatch.setattr(worker, 'process_run', process_run)
    now = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=4) as assessments, ThreadPoolExecutor(max_workers=2) as workspaces:
        dispatcher = worker.PilotDispatcher(assessments, workspaces, now)
        slow_turn, second_turn = dispatcher.dispatch(now, tick=0)
        try:
            assert blocked.wait(4)
            assert second_turn.result(timeout=4)
            assert completed == [second_run]
            active_turn, third_turn = dispatcher.dispatch(now, tick=1)
            assert active_turn is slow_turn
            assert third_turn.result(timeout=4)
            assert completed == [second_run, third_run]
            assert not slow_turn.done()
        finally:
            release.set()
            slow_turn.result(timeout=4)
