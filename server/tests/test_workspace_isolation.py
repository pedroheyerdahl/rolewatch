import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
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


def insert_job(job_id, status='Not applied yet'):
    with store.db() as conn:
        conn.execute('''INSERT INTO jobs(id,title,company,url,current_version,posting,status)
            VALUES (%s, 'Engineer', 'Example', 'https://example.test/job', 'v1', %s, %s)''',
            (job_id, Jsonb({'raw': {}}), status))


def test_workspace_isolates_profile_schedule_jobs_and_application_events(pilot_database):
    alice, bob = 'user_alice', 'user_bob'
    assert store.provision_workspace(alice) != store.provision_workspace(bob)
    client = TestClient(api.app)

    with workspace_scope(alice):
        with store.db() as conn:
            store.save_profile(conn, {'facts': [{'id': 'resume', 'text': 'Alice private résumé'}], 'languages': ['pt']})
            conn.execute("UPDATE profile SET search_times=ARRAY['09:00']")
        insert_job('same-opening')
        insert_job('alice-only')
        assert client.put('/api/jobs/same-opening/application', json={'status': 'Submitted'}).status_code == 200

    with workspace_scope(bob):
        insert_job('same-opening')
        assert client.get('/api/profile').json() == {'facts': [], 'languages': []}
        assert client.get('/api/schedule').json() == {'times': []}
        assert client.get('/api/jobs/alice-only').status_code == 404
        assert client.put('/api/jobs/alice-only/application', json={'status': 'Rejected'}).status_code == 404
        assert client.get('/api/jobs/same-opening').json()['status'] == 'Not applied yet'
        assert client.put('/api/jobs/same-opening/application', json={'status': 'Interviewing'}).status_code == 200
        with store.db() as conn:
            assert conn.execute('SELECT status FROM application_events').fetchall() == [{'status': 'Interviewing'}]

    with workspace_scope(alice):
        assert client.get('/api/profile').json()['facts'][0]['text'] == 'Alice private résumé'
        assert client.get('/api/schedule').json() == {'times': ['09:00']}
        assert client.get('/api/jobs/same-opening').json()['status'] == 'Submitted'
        with store.db() as conn:
            assert conn.execute('SELECT status FROM application_events').fetchall() == [{'status': 'Submitted'}]


def test_workspace_scope_rejects_unregistered_subjects_and_has_no_public_fallback(pilot_database):
    store.provision_workspace('user_registered')
    with store.db() as conn:
        conn.execute('CREATE TABLE public.legacy_private_data (id int)')
    with pytest.raises(store.WorkspaceNotFound), workspace_scope('user_unregistered'):
        pytest.fail('An unregistered user acquired a workspace')
    outer_url = store.database_url()
    with workspace_scope('user_registered'), store.db() as conn:
        assert conn.execute("SELECT to_regclass('legacy_private_data') AS relation").fetchone() == {'relation': None}
        assert conn.execute("SELECT 1 FROM pg_extension WHERE extname='vector'").fetchone()
    assert store.database_url() == outer_url
    with pytest.raises(RuntimeError, match='requires a workspace'):
        store.initialize()


def test_workspace_provisioning_is_atomic_on_retry(pilot_database):
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(store.provision_workspace, ['user_same', 'user_same'])
    assert first == second == store.provision_workspace('user_same')
    with workspace_scope('user_same'), store.db() as conn:
        assert conn.execute('SELECT count(*) FROM profile').fetchone()['count'] == 1
        assert conn.execute('SELECT count(*) FROM sources').fetchone()['count'] == len(store.STARTER_SOURCES)


def test_pilot_provisioning_requires_a_separate_database_from_legacy(pilot_database):
    store.initialize()
    with pytest.raises(RuntimeError, match='Use a dedicated database'):
        store.provision_workspace('user_unexpected')
    with store.db() as conn:
        assert conn.execute('SELECT to_regnamespace(\'rolewatch_control\') AS namespace').fetchone() == {'namespace': None}
        assert conn.execute('SELECT count(*) FROM public.profile').fetchone()['count'] == 1


def test_equal_checkpoint_thread_ids_are_isolated(pilot_database):
    config = {'configurable': {'thread_id': 'same-assessment', 'checkpoint_ns': ''}}
    for subject in ('user_alice', 'user_bob'):
        store.provision_workspace(subject)
        with workspace_scope(subject), PostgresSaver.from_conn_string(store.database_url()) as saver:
            saver.setup()
            assert saver.get(config) is None
            checkpoint = empty_checkpoint()
            checkpoint['channel_values']['private'] = subject
            saver.put(config, checkpoint, {'source': 'input', 'step': -1, 'parents': {}}, {})
    with workspace_scope('user_alice'), PostgresSaver.from_conn_string(store.database_url()) as saver:
        assert saver.get(config)['channel_values']['private'] == 'user_alice'


def test_assessment_threads_read_the_selected_workspace(pilot_database, monkeypatch):
    store.provision_workspace('user_alice')
    store.provision_workspace('user_bob')
    with workspace_scope('user_alice'), store.db() as conn:
        store.save_profile(conn, {'facts': [], 'languages': ['pt']})

    simultaneous = Barrier(2, timeout=5)
    languages = []

    def assess(task, graph):
        simultaneous.wait()
        with store.db() as conn:
            languages.append(store.profile_data(conn)['languages'])

    monkeypatch.setattr(worker, 'assess', assess)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with workspace_scope('user_alice'):
            worker.assess_batch(pool, ['a1', 'a2'], None)
        with workspace_scope('user_bob'):
            worker.assess_batch(pool, ['b1', 'b2'], None)
    assert languages == [['pt'], ['pt'], [], []]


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
        assert client.get('/api/profile', headers=token()).status_code == 200
        assert client.put('/api/profile', headers=token(), json={'facts': [], 'languages': ['pt']}).status_code == 200
        assert client.get('/api/profile', headers=token('user_impostor')).status_code == 403
        assert client.get('/api/profile', headers=token(email='changed@example.test', aud='rolewatch-api')).json()['languages'] == ['pt']
        store.allow_workspace_email('bob@example.test')
        bob = token('user_bob', 'bob@example.test')
        assert client.get('/api/profile', headers=bob).json()['languages'] == []
        assert client.get('/api/schedule', headers=bob).json() == {'times': []}
        assert client.get('/api/profile').status_code == 401


def test_pilot_worker_schedules_each_workspace_and_continues_after_a_bad_one(pilot_database, monkeypatch):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    alice_id = store.provision_workspace('user_alice')
    bob_id = store.provision_workspace('user_bob')
    for subject, language, schedule in [('user_alice', 'pt', 'bad'), ('user_bob', 'en', '08:30')]:
        with workspace_scope(subject), store.db() as conn:
            store.save_profile(conn, {'facts': [], 'languages': [language]})
            conn.execute('UPDATE profile SET search_times=%s', ([schedule],))

    seen = []

    def process_run(run):
        with store.db() as conn:
            seen.append((store.profile_data(conn)['languages'], run['kind']))
            conn.execute("UPDATE runs SET state='complete', collection_started_at=%s WHERE id=%s", (now, run['id']))

    monkeypatch.setattr(worker, 'process_run', process_run)
    now = datetime.now(ZoneInfo('America/Sao_Paulo')).replace(hour=9, minute=0, second=0, microsecond=0)
    started_at = now - timedelta(hours=2)
    with ThreadPoolExecutor(max_workers=2) as pool, ThreadPoolExecutor(max_workers=2) as workspaces:
        dispatcher = worker.PilotDispatcher(pool, workspaces, started_at)
        assert any([turn.result(timeout=8) for turn in dispatcher.dispatch(now, tick=0)])
        assert seen == [(['en'], 'search')]
        assert set(dispatcher.states) == {alice_id, bob_id}
        with workspace_scope('user_alice'), store.db() as conn:
            assert conn.execute('SELECT count(*) FROM runs').fetchone()['count'] == 0
            conn.execute("UPDATE profile SET search_times=ARRAY['08:00']")
        assert any([turn.result(timeout=8) for turn in dispatcher.dispatch(now, tick=31)])
        assert seen == [(['en'], 'search'), (['pt'], 'search')]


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
    store.provision_workspace('user_new')
    with workspace_scope('user_new'), store.db() as conn:
        assert store.search_times(conn) == []
        assert not conn.execute("SELECT 1 FROM jobs").fetchone()


def test_adopt_refuses_an_unrelated_table_without_moving_data(pilot_database):
    store.initialize()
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

    store.provision_workspace('user_alice')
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

    subjects = {store.provision_workspace(subject): subject for subject in ('user_alice', 'user_bob', 'user_carol')}
    first, second, third = [subjects[key] for key in sorted(subjects)]
    with workspace_scope(first), store.db() as conn:
        slow_run = store.enqueue_run(conn, 'demo')
    with workspace_scope(second), store.db() as conn:
        second_run = store.enqueue_run(conn, 'demo')
    with workspace_scope(third), store.db() as conn:
        third_run = store.enqueue_run(conn, 'demo')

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
