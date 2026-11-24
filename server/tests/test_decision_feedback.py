from contextlib import contextmanager
from fastapi.testclient import TestClient
from rolewatch import api


def test_skip_rejects_a_stale_version(monkeypatch):
    class Connection:
        def execute(self, sql, params):
            return self
        def fetchone(self):
            return {"current_version": "b" * 64, "status": "Not applied yet"}
    @contextmanager
    def db():
        yield Connection()
    monkeypatch.setattr(api, "db", db)
    response = TestClient(api.app).post('/api/jobs/example/skip', json={"version": "a" * 64, "reason": "work-mismatch"})
    assert response.status_code == 409


def test_decisions_and_undo_preserve_later_actions(monkeypatch):
    import os
    import pytest
    from contextlib import nullcontext
    from psycopg.types.json import Jsonb
    from rolewatch.store import db, initialize
    if not os.getenv('ROLEWATCH_TEST_DB_URL'):
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', os.environ['ROLEWATCH_TEST_DB_URL'])
    initialize()
    version = 'd' * 64
    with db() as conn:
        monkeypatch.setattr(api, 'db', lambda: nullcontext(conn))
        conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting) VALUES ('decision-test','Role','Company','https://example.test',%s,%s)", (version, Jsonb({'raw': {}})))
        conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,'decision-test','complete','{}',%s)", (version, Jsonb({'outcome': 'strong', 'reason': 'Good fit', 'evidence': [{'quote': 'SQL', 'fact_ids': []}]})))
        client = TestClient(api.app)
        skip = client.post('/api/jobs/decision-test/skip', json={'version': version, 'reason': 'work-mismatch'}).json()
        feedback = client.get('/api/screening-feedback').json()['entries'][0]
        assert feedback['reason'] == 'work-mismatch' and feedback['evidence']['evidence'][0]['quote'] == 'SQL'
        restore = client.post('/api/jobs/decision-test/restore', json={'version': version, 'reason': 'changed-mind'}).json()
        assert client.post('/api/jobs/decision-test/undo', json={'version': version, 'decision_id': skip['decision_id']}).status_code == 409
        assert client.post('/api/jobs/decision-test/undo', json={'version': version, 'decision_id': restore['decision_id']}).status_code == 200
        assert conn.execute("SELECT status FROM jobs WHERE id='decision-test'").fetchone()['status'] == 'Decided not to apply'
        assert [entry['reason'] for entry in client.get('/api/screening-feedback').json()['entries']
                if entry['job_id'] == 'decision-test'] == ['work-mismatch']
        conn.rollback()


def test_restoring_skipped_history_surfaces_it_without_a_live_source_or_assessment(monkeypatch):
    import os
    import pytest
    from contextlib import nullcontext
    from psycopg.types.json import Jsonb
    from rolewatch.store import db, initialize
    if not os.getenv('ROLEWATCH_TEST_DB_URL'):
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', os.environ['ROLEWATCH_TEST_DB_URL'])
    initialize()
    with db() as conn:
        monkeypatch.setattr(api, 'db', lambda: nullcontext(conn))
        client = TestClient(api.app)
        for index, (live, assessed) in enumerate([(False, False), (True, False), (False, True), (True, True)]):
            job_id = f'history-restore-{index}'
            version = str(index + 1) * 64
            conn.execute('INSERT INTO jobs(id,title,company,url,current_version,posting,status) VALUES (%s,%s,%s,%s,%s,%s,%s)',
                         (job_id, 'Historical role', 'Company', 'https://example.test', version, Jsonb({'raw': {}}), 'Decided not to apply'))
            if live:
                conn.execute("INSERT INTO job_sources(job_id,source_id,on_board) VALUES (%s,'test-source',true)", (job_id,))
            if assessed:
                conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,%s,'complete','{}',%s)",
                             (version, job_id, Jsonb({'outcome': 'strong'})))
            restored = client.post(f'/api/jobs/{job_id}/restore', json={'version': version, 'reason': ''})
            assert restored.status_code == 200, restored.text
            detail = client.get(f'/api/jobs/{job_id}').json()
            assert detail['restored_screening']['restored_from'] == 'skipped'
            assert detail['has_live_source'] == live
            assert detail['has_current_assessment'] == assessed
            ids = {job['id'] for job in client.get('/api/jobs/browse?queue=review').json()['jobs']}
            assert job_id in ids
            undone = client.post(f'/api/jobs/{job_id}/undo', json={'version': version, 'decision_id': restored.json()['decision_id']})
            assert undone.status_code == 200, undone.text
            assert client.get(f'/api/jobs/{job_id}').json()['status'] == 'Decided not to apply'
            assert job_id not in {job['id'] for job in client.get('/api/jobs/browse?queue=review').json()['jobs']}
        conn.rollback()


def test_skipped_restore_preserves_screening_snapshot_and_offboard_screened_restore(monkeypatch):
    import os
    import pytest
    from contextlib import nullcontext
    from psycopg.types.json import Jsonb
    from rolewatch.store import db, initialize
    if not os.getenv('ROLEWATCH_TEST_DB_URL'):
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', os.environ['ROLEWATCH_TEST_DB_URL'])
    initialize()
    version = 'a' * 64
    snapshot = {'version': version, 'outcome': 'excluded', 'reason': 'Location', 'evidence': [], 'screening_stage': 'geography'}
    with db() as conn:
        monkeypatch.setattr(api, 'db', lambda: nullcontext(conn))
        client = TestClient(api.app)
        conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting,status,restore_override) VALUES ('history-screened','Role','Company','https://example.test',%s,%s,'Decided not to apply',%s)", (version, Jsonb({'raw': {}}), Jsonb(snapshot)))
        restore = client.post('/api/jobs/history-screened/restore', json={'version': version, 'reason': ''}).json()
        assert client.get('/api/jobs/history-screened').json()['restored_screening'] == {**snapshot, 'restored_from': 'skipped'}
        assert 'history-screened' in {job['id'] for job in client.get('/api/jobs/browse?queue=review').json()['jobs']}
        assert client.post('/api/jobs/history-screened/undo', json={'version': version, 'decision_id': restore['decision_id']}).status_code == 200
        assert client.get('/api/jobs/history-screened').json()['restored_screening'] == snapshot
        conn.execute("UPDATE jobs SET status='Not applied yet' WHERE id='history-screened'")
        assert 'history-screened' not in {job['id'] for job in client.get('/api/jobs/browse?queue=review').json()['jobs']}
        conn.rollback()
