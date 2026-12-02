import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql
from psycopg.conninfo import make_conninfo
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


@pytest.fixture
def pilot_database(monkeypatch):
    admin_url = os.getenv('ROLEWATCH_TEST_DB_URL')
    if not admin_url:
        pytest.skip('requires a disposable pgvector database')
    database_name = f'rolewatch_pilot_{uuid4().hex}'
    name = sql.Identifier(database_name)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(name))
        try:
            monkeypatch.setenv('DATABASE_URL', make_conninfo(admin_url, dbname=database_name))
            monkeypatch.setenv('ROLEWATCH_SEARCH_TIMES', '08:00,19:00')
            yield
        finally:
            admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(name))


def insert_job(job_id, company='Example'):
    with store.db() as conn:
        conn.execute('''INSERT INTO jobs(id,title,company,url,current_version,posting)
            VALUES (%s, 'Engineer', %s, 'https://example.test/job', 'v1', %s)''',
            (job_id, company, Jsonb({'raw': {}})))


def test_company_block_matches_existing_jobs_and_new_leads(pilot_database):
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


def test_workspace_search_path_has_no_public_fallback(pilot_database):
    new_workspace('user_registered')
    with store.db() as conn:
        conn.execute('CREATE TABLE public.legacy_private_data (id int)')
    outer_url = store.database_url()
    with workspace_scope('user_registered'), store.db() as conn:
        assert conn.execute("SELECT to_regclass('legacy_private_data') AS relation").fetchone() == {'relation': None}
        assert conn.execute("SELECT 1 FROM pg_extension WHERE extname='vector'").fetchone()
    assert store.database_url() == outer_url
    with pytest.raises(RuntimeError, match='requires a workspace'):
        store.initialize()


def test_api_pool_reuses_connections_without_leaking_workspace(pilot_database):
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


def test_workspace_provisioning_is_atomic_on_retry(pilot_database):
    invite = ('user_same', 'same@example.test')
    store.allow_workspace_email(invite[1])
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: store.provision_workspace(*invite), range(2))
    assert first == second == store.provision_workspace(*invite)
    with workspace_scope('user_same'), store.db() as conn:
        assert conn.execute('SELECT count(*) FROM profile').fetchone()['count'] == 1
        assert conn.execute('SELECT count(*) FROM sources').fetchone()['count'] == len(store.STARTER_SOURCES)


def test_assessment_threads_isolate_equal_checkpoint_ids(pilot_database, monkeypatch):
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


def test_checkpoint_cleanup_only_prunes_completed_assessments_in_this_workspace(pilot_database, monkeypatch):
    from datetime import datetime, timezone

    states = {
        'finished-a': 'complete',
        'finished-b': 'complete',
        'missing-result': 'complete',
        'awaiting-review': 'review',
        'retry-queued': 'queued',
        'in-progress': 'running',
        'failed': 'error',
        'superseded': 'superseded',
    }
    checkpoint_tables = ('checkpoints', 'checkpoint_blobs', 'checkpoint_writes')
    for subject in ('user_alice', 'user_bob'):
        with store.bind_workspace(new_workspace(subject)):
            insert_job('opening')
            with store.db() as conn, PostgresSaver.from_conn_string(store.database_url()) as saver:
                saver.setup()
                for version, state in states.items():
                    conn.execute(
                        """INSERT INTO assessments(version,job_id,state,input,result)
                           VALUES (%s,'opening',%s,'{}',%s)""",
                        (version, state, None if version == 'missing-result' else Jsonb({'outcome': 'strong'})),
                    )
                    config = {'configurable': {'thread_id': version, 'checkpoint_ns': ''}}
                    checkpoint = empty_checkpoint()
                    checkpoint['channel_values']['evidence'] = ['saved']
                    checkpoint['channel_versions']['evidence'] = 'v1'
                    saved = saver.put(config, checkpoint, {'source': 'input', 'step': -1, 'parents': {}},
                                      {'evidence': 'v1'})
                    saver.put_writes(saved, [('evidence', ['pending'])], 'task')

    def threads(conn, table):
        return {row['thread_id'] for row in conn.execute(sql.SQL('SELECT thread_id FROM {}').format(sql.Identifier(table)))}

    monkeypatch.setattr(worker, 'CHECKPOINT_PRUNE_BATCH_SIZE', 1)
    now = datetime.now(timezone.utc)
    worker_state = worker.WorkerState(now)
    with workspace_scope('user_alice'):
        with store.db() as conn:
            for table in checkpoint_tables:
                assert threads(conn, table) == set(states)
        worker.check_schedule(worker_state, now, tick=0)
        with store.db() as conn:
            for table in checkpoint_tables:
                assert threads(conn, table) == set(states) - {'finished-a'}
        worker.check_schedule(worker_state, now, tick=30)
        worker.check_schedule(worker_state, now, tick=60)
        with store.db() as conn:
            for table in checkpoint_tables:
                assert threads(conn, table) == set(states) - {'finished-a', 'finished-b'}
            assert {
                row['version']: row['result']['outcome']
                for row in conn.execute("SELECT version,result FROM assessments WHERE state='complete' AND result IS NOT NULL")
            } == {'finished-a': 'strong', 'finished-b': 'strong'}
    with workspace_scope('user_bob'), store.db() as conn:
        for table in checkpoint_tables:
            assert threads(conn, table) == set(states)


def test_pilot_api_validates_workos_tokens_and_consumes_invites(pilot_database, monkeypatch):
    from datetime import datetime, timedelta, timezone

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    issuer = 'https://api.workos.com/user_management/client_test'
    monkeypatch.setenv('ROLEWATCH_AUTH_MODE', 'workos')
    monkeypatch.setenv('WORKOS_ISSUER', issuer)
    monkeypatch.setenv('WORKOS_JWKS_URL', 'https://api.workos.com/test-rolewatch-jwks')
    monkeypatch.setenv('WORKOS_CLIENT_ID', 'client_test')
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
    monkeypatch.setattr(jwt.PyJWKClient, 'fetch_data', lambda _: {'keys': [{**public, 'kid': 'rolewatch-test-key'}]})

    def token(subject='user_alice', email='alice@example.test', key=signing_key, **changes):
        now = datetime.now(timezone.utc)
        claims = {'iss': issuer, 'client_id': 'client_test', 'sub': subject,
                  'sid': f'session_{subject}', 'auth_time': int(now.timestamp()),
                  'iat': now, 'exp': now + timedelta(minutes=5), 'email': email, 'email_verified': True}
        return {'Authorization': 'Bearer ' + jwt.encode({**claims, **changes}, key, algorithm='RS256',
                                                         headers={'kid': 'rolewatch-test-key'})}

    with TestClient(api.app) as client:
        assert client.get('/api/health').status_code == 200
        assert client.get('/api/profile').status_code == 401
        assert client.get('/api/profile', headers={'X-WorkOS-User': 'user_alice'}).status_code == 401
        assert client.get('/api/profile', headers=token()).status_code == 403
        store.allow_workspace_email('ALICE@example.test')
        for bad in [token(client_id='client_other', aud='rolewatch-api'), token(client_id=None),
                    token(iss='https://other.example'), token(key=other_key), token(sub_type='agent'),
                    token(exp=datetime.now(timezone.utc) - timedelta(minutes=2))]:
            assert client.get('/api/profile', headers=bad).status_code == 401
        assert client.get('/api/profile', headers=token(email_verified=False)).status_code == 403
        alice = token()
        assert client.get('/api/profile', headers=alice).status_code == 200
        assert client.post('/api/onboarding/dismiss').status_code == 401
        assert client.post('/api/onboarding/dismiss', headers=alice).status_code == 200
        assert client.post('/api/onboarding/dismiss', headers=alice).status_code == 200
        assert client.put('/api/profile', headers=alice, json={'facts': [], 'languages': ['pt']}).status_code == 200
        assert client.get('/api/runs/latest?include_onboarding=true', headers=alice).json()['onboarding']['hidden']
        assert 'onboarding_hidden' not in client.get('/api/profile', headers=alice).json()
        assert client.put('/api/schedule', headers=alice, json={'times': ['09:00']}).status_code == 200
        assert client.get('/api/profile', headers=token('user_impostor')).status_code == 403
        assert store.workspace_id_for_subject('user_impostor') is None
        assert client.get('/api/profile', headers=token(email='changed@example.test', aud='rolewatch-api')).json()['languages'] == ['pt']
        store.allow_workspace_email('bob@example.test')
        bob = token('user_bob', 'bob@example.test')
        assert client.get('/api/profile', headers=bob).json()['languages'] == []
        profile = {'facts': [{'id': 'skill-manual-rust', 'text': 'Skill: Rust'}], 'languages': [],
                   'missing_skills': ['Python', 'python', 'RUST']}
        assert client.put('/api/profile', headers=alice, json=profile).json()['missing_skills'] == ['Python']
        assert not client.get('/api/profile', headers=bob).json().get('missing_skills')
        watched = client.post('/api/companies/watch', headers=alice,
                              json={'name': 'Example', 'url': 'https://jobs.lever.co/example'}).json()
        assert watched['url'] == 'https://api.lever.co/v0/postings/example'
        assert client.put('/api/companies/block', headers=alice, json={'name': 'Example', 'blocked': True}).status_code == 200
        assert client.get('/api/companies', headers=alice).json()['blocked'] == ['example']
        assert all(row['id'] != watched['id'] for row in client.get('/api/companies', headers=bob).json()['watched'])
        assert client.get('/api/companies', headers=bob).json()['blocked'] == []
        assert client.delete(f"/api/sources/{watched['id']}", headers=alice).status_code == 200
        assert all(row['id'] != watched['id'] for row in client.get('/api/companies', headers=alice).json()['watched'])
        assert client.put('/api/companies/block', headers=alice, json={'name': 'example', 'blocked': False}).status_code == 200
        assert client.get('/api/companies', headers=alice).json()['blocked'] == []
        assert not client.get('/api/runs/latest?include_onboarding=true', headers=bob).json()['onboarding']['hidden']
        assert client.get('/api/schedule', headers=bob).json() == {'times': []}
        for subject in ('user_alice', 'user_bob'):
            with workspace_scope(subject):
                insert_job('same-opening')
                if subject == 'user_alice':
                    insert_job('alice-only')
        assert client.get('/api/jobs/alice-only', headers=bob).status_code == 404
        assert client.put('/api/jobs/alice-only/application', headers=bob, json={'status': 'Rejected'}).status_code == 404
        for subject, headers, status in [('user_alice', alice, 'Submitted'), ('user_bob', bob, 'Interviewing')]:
            assert client.put('/api/jobs/same-opening/application', headers=headers, json={'status': status}).status_code == 200
            with workspace_scope(subject), store.db() as conn:
                assert conn.execute('SELECT status FROM application_events').fetchall() == [{'status': status}]
        assert client.get('/api/jobs/same-opening', headers=alice).json()['status'] == 'Submitted'
        assert client.get('/api/schedule', headers=alice).json() == {'times': ['09:00']}
        weekly = {'mode': 'weekly', 'weekdays': [0, 2], 'times': ['14:45']}
        assert client.put('/api/schedule', headers=alice, json=weekly).json() == weekly
        assert client.put('/api/profile', headers=alice, json={'facts': [], 'languages': ['pt']}).status_code == 200
        assert client.get('/api/schedule', headers=alice).json() == weekly
        assert client.get('/api/schedule', headers=bob).json() == {'times': []}
        date = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
        interval = {'mode': 'interval', 'hours': 3, 'date': date, 'times': ['14:15']}
        assert client.put('/api/schedule', headers=alice, json=interval).json() == interval
        with workspace_scope('user_alice'), store.db() as conn:
            anchor = store.search_rule(conn)['anchor']
        assert client.put('/api/schedule', headers=alice, json=interval).json() == interval
        with workspace_scope('user_alice'), store.db() as conn:
            assert store.search_rule(conn)['anchor'] == anchor
        invalid_cron = {'mode': 'cron', 'expression': '60 9 * * *'}
        invalid = client.put('/api/schedule', headers=alice, json=invalid_cron)
        assert invalid.status_code == 422 and 'five-field cron' in invalid.json()['detail']
        assert client.get('/api/schedule', headers=alice).json() == interval
        cron = {'mode': 'cron', 'expression': '0 9 * * MON-FRI'}
        saved_cron = client.put('/api/schedule', headers=alice, json=cron).json()
        assert saved_cron['expression'] == cron['expression'] and saved_cron['next_run']
        assert client.get('/api/schedule', headers=alice).json()['expression'] == cron['expression']
        assert client.get('/api/schedule', headers=bob).json() == {'times': []}
        assert client.put('/api/schedule', headers=alice, json={'times': []}).json() == {'times': []}
        with workspace_scope('user_alice'), store.db() as conn:
            assert store.search_rule(conn) is None


@pytest.mark.parametrize('finished_state', ['complete', 'partial'])
def test_onboarding_uses_saved_profile_and_discovery_history(pilot_database, finished_state):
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
        assert defaults['titles'] == defaults['skills'] == []
        assert overview()['onboarding'] == {
            'brief_saved': False, 'has_evidence': False, 'search_completed': False, 'hidden': False,
        }
        api.update_criteria(api.SearchCriteria(**{**defaults, 'skills': ['Build production pipelines']}))
        assert overview()['onboarding']['brief_saved']
        api.update_profile(api.Profile(facts=[{'id': 'manual-python', 'text': 'Built production pipelines.'}], languages=[]))
        assert overview()['onboarding']['has_evidence']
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


def test_pilot_worker_schedules_each_workspace_and_continues_after_a_bad_one(pilot_database, monkeypatch):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    for subject, schedule in [('user_alice', 'bad'), ('user_bob', '08:30')]:
        with store.bind_workspace(new_workspace(subject)), store.db() as conn:
            conn.execute('UPDATE profile SET search_times=%s', ([schedule],))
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


def test_adopt_legacy_owner_preserves_history_and_schedule(pilot_database):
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

    with pytest.raises(RuntimeError, match='Expected database'):
        store.adopt_legacy_workspace('user_owner', expected_database='wrong-database')
    workspace_id = store.adopt_legacy_workspace('user_owner', expected_database=database_name)
    assert store.workspace_id_for_subject('user_owner') == workspace_id
    with workspace_scope('user_owner'):
        store.initialize()
    with workspace_scope('user_owner'), store.db() as conn:
        assert store.search_times(conn) == ['08:00', '19:00']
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
        assert store.search_times(conn) == []
        assert not conn.execute("SELECT 1 FROM jobs").fetchone()


def test_adopt_refuses_an_unrelated_table_without_moving_data(pilot_database):
    store.initialize()
    with pytest.raises(RuntimeError, match='Use a dedicated database'):
        store.initialize_pilot()
    with store.db() as conn:
        database_name = conn.info.dbname
        conn.execute('CREATE TABLE public.other_app (id int)')
    with pytest.raises(RuntimeError, match='Unexpected relations'):
        store.adopt_legacy_workspace('user_owner', expected_database=database_name)
    with store.db() as conn:
        assert conn.execute('SELECT count(*) FROM public.profile').fetchone()['count'] == 1
        assert conn.execute("SELECT to_regnamespace('rolewatch_control') AS namespace").fetchone() == {'namespace': None}


def test_pilot_worker_requeues_claims_after_an_unexpected_failure(pilot_database, monkeypatch):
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


def test_a_blocked_search_does_not_hold_up_the_next_workspace(pilot_database, monkeypatch):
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
