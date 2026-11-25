from rolewatch.store import identity_keys


def test_uuid_identity_requires_same_employer_and_title():
    uid = '990a102e-3596-49ac-b527-9addc25771c4'
    direct = {'company': 'TRM Labs', 'title': 'Data Engineer', 'url': f'https://trmlabs.com/careers/{uid}'}
    ats = {**direct, 'url': f'https://jobs.ashbyhq.com/trm-labs/{uid}/application'}
    assert set(identity_keys(direct)) & set(identity_keys(ats))
    assert not set(identity_keys(direct)) & set(identity_keys({**ats, 'title': 'Engineer'}))
    assert not set(identity_keys(direct)) & set(identity_keys({**ats, 'company': 'Other'}))
    assert not set(identity_keys(direct)) & set(identity_keys({**ats, 'url': 'https://else.com/jobs/123'}))


def test_web_duplicate_keeps_active_native_and_tracked_status(monkeypatch):
    import os
    import pytest
    from rolewatch.store import db, enqueue_run, ingest_posting, initialize, posting_id, record_presence, version_posting
    test_db = os.getenv('ROLEWATCH_TEST_DB_URL')
    if not test_db:
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', test_db)
    initialize()
    uid = '990a102e-3596-49ac-b527-9addc25771c4'
    ats = {'company': 'TRM Labs', 'title': 'Data Engineer', 'key': 'ashby:test:' + uid,
           'url': 'https://jobs.ashbyhq.com/trm-labs/' + uid, 'description': 'Native content'}
    web = {**ats, 'key': 'web:example', 'url': 'https://trmlabs.com/careers/' + uid, 'description': 'Web content'}
    with db() as conn:
        run = enqueue_run(conn, 'live')
        version_posting(conn, ats, {'facts': [], 'languages': []}, 'manual', run)
        # Simulate the preexisting index, without the new UUID key.
        conn.execute('UPDATE jobs SET identity_keys=%s WHERE id=%s', (['old'], posting_id(ats)))
        record_presence(conn, 'native-board', [posting_id(ats)])
        resolved, queued, _ = ingest_posting(conn, web, {'facts': [], 'languages': []}, 'manual', run)
        assert resolved == posting_id(ats) and not queued
        assert conn.execute('SELECT posting FROM jobs WHERE id=%s', (resolved,)).fetchone()['posting']['description'] == 'Native content'
        conn.execute("UPDATE jobs SET status='Submitted' WHERE id=%s", (resolved,))
        assert ingest_posting(conn, web, {'facts': [], 'languages': []}, 'manual', run) == (resolved, False, 'tracked')
        conn.rollback()
