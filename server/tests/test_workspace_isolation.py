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

    with store.workspace_scope(alice):
        with store.db() as conn:
            store.save_profile(conn, {'facts': [{'id': 'resume', 'text': 'Alice private résumé'}], 'languages': ['pt']})
            conn.execute("UPDATE profile SET search_times=ARRAY['09:00']")
        insert_job('same-opening')
        insert_job('alice-only')
        assert client.put('/api/jobs/same-opening/application', json={'status': 'Submitted'}).status_code == 200

    with store.workspace_scope(bob):
        insert_job('same-opening')
        assert client.get('/api/profile').json() == {'facts': [], 'languages': []}
        assert client.get('/api/schedule').json() == {'times': []}
        assert client.get('/api/jobs/alice-only').status_code == 404
        assert client.put('/api/jobs/alice-only/application', json={'status': 'Rejected'}).status_code == 404
        assert client.get('/api/jobs/same-opening').json()['status'] == 'Not applied yet'
        assert client.put('/api/jobs/same-opening/application', json={'status': 'Interviewing'}).status_code == 200
        with store.db() as conn:
            assert conn.execute('SELECT status FROM application_events').fetchall() == [{'status': 'Interviewing'}]

    with store.workspace_scope(alice):
        assert client.get('/api/profile').json()['facts'][0]['text'] == 'Alice private résumé'
        assert client.get('/api/schedule').json() == {'times': ['09:00']}
        assert client.get('/api/jobs/same-opening').json()['status'] == 'Submitted'
        with store.db() as conn:
            assert conn.execute('SELECT status FROM application_events').fetchall() == [{'status': 'Submitted'}]


def test_workspace_scope_rejects_unregistered_subjects_and_has_no_public_fallback(pilot_database):
    store.provision_workspace('user_registered')
    with store.db() as conn:
        conn.execute('CREATE TABLE public.legacy_private_data (id int)')
    with pytest.raises(store.WorkspaceNotFound), store.workspace_scope('user_unregistered'):
        pytest.fail('An unregistered user acquired a workspace')
    outer_url = store.database_url()
    with store.workspace_scope('user_registered'), store.db() as conn:
        assert conn.execute("SELECT to_regclass('legacy_private_data') AS relation").fetchone() == {'relation': None}
        assert conn.execute("SELECT 1 FROM pg_extension WHERE extname='vector'").fetchone()
    assert store.database_url() == outer_url
    with pytest.raises(RuntimeError, match='requires a workspace'):
        store.initialize()


def test_workspace_provisioning_is_atomic_on_retry(pilot_database):
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(store.provision_workspace, ['user_same', 'user_same'])
    assert first == second == store.provision_workspace('user_same')
    with store.workspace_scope('user_same'), store.db() as conn:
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
        with store.workspace_scope(subject), PostgresSaver.from_conn_string(store.database_url()) as saver:
            saver.setup()
            assert saver.get(config) is None
            checkpoint = empty_checkpoint()
            checkpoint['channel_values']['private'] = subject
            saver.put(config, checkpoint, {'source': 'input', 'step': -1, 'parents': {}}, {})
    with store.workspace_scope('user_alice'), PostgresSaver.from_conn_string(store.database_url()) as saver:
        assert saver.get(config)['channel_values']['private'] == 'user_alice'


def test_assessment_threads_read_the_selected_workspace(pilot_database, monkeypatch):
    store.provision_workspace('user_alice')
    store.provision_workspace('user_bob')
    with store.workspace_scope('user_alice'), store.db() as conn:
        store.save_profile(conn, {'facts': [], 'languages': ['pt']})

    simultaneous = Barrier(2, timeout=5)
    languages = []

    def assess(task, graph):
        simultaneous.wait()
        with store.db() as conn:
            languages.append(store.profile_data(conn)['languages'])

    monkeypatch.setattr(worker, 'assess', assess)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with store.workspace_scope('user_alice'):
            worker.assess_batch(pool, ['a1', 'a2'], None)
        with store.workspace_scope('user_bob'):
            worker.assess_batch(pool, ['b1', 'b2'], None)
    assert languages == [['pt'], ['pt'], [], []]
