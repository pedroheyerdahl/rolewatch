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


def test_web_first_then_active_board_does_not_thrash(monkeypatch):
    import os
    import pytest
    from rolewatch.store import db, enqueue_run, ingest_posting, initialize, record_presence
    test_db = os.getenv('ROLEWATCH_TEST_DB_URL')
    if not test_db:
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', test_db)
    initialize()
    uid = '4ab47068-65ee-4f77-bf67-e930f9e29498'
    web = {'company': 'Example', 'title': 'Engineer', 'key': 'web:example-2',
           'url': 'https://example.com/careers/' + uid, 'description': 'Web content'}
    ats = {**web, 'key': 'ashby:test:' + uid, 'url': 'https://jobs.ashbyhq.com/example/' + uid,
           'description': 'Native content'}
    profile = {'facts': [], 'languages': []}
    with db() as conn:
        run = enqueue_run(conn, 'live')
        canonical, _, _ = ingest_posting(conn, web, profile, 'manual', run)
        assert ingest_posting(conn, ats, profile, 'manual', run)[0] == canonical
        record_presence(conn, 'native-board', [canonical])
        assert ingest_posting(conn, web, profile, 'manual', run)[:2] == (canonical, False)
        assert conn.execute('SELECT posting FROM jobs WHERE id=%s', (canonical,)).fetchone()['posting']['description'] == 'Native content'
        conn.rollback()


def test_shared_form_does_not_merge_distinct_web_openings():
    first = {'key': 'web:1', 'company': 'Acme', 'title': 'Data Engineer',
             'url': 'https://acme.com/jobs/1', 'application_url': 'https://acme.com/apply'}
    second = {**first, 'key': 'web:2', 'url': 'https://acme.com/jobs/2'}
    assert set(identity_keys(first)).isdisjoint(identity_keys(second))
    ats = 'https://jobs.lever.co/acme/exact'
    assert set(identity_keys({**first, 'application_url': ats})) & set(identity_keys({'url': ats}))


def test_same_board_reposts_require_matching_content_location_and_pay():
    original = {
        "company": "encora10", "title": "Senior Data Engineer", "location": "Campinas",
        "description": "Build and operate the data platform and own pipeline reliability. " * 6,
        "url": "https://job-boards.greenhouse.io/encora10/jobs/5252786007",
    }
    copy = {**original, "url": "https://job-boards.greenhouse.io/encora10/jobs/5303899007",
            "description": "  ".join(original["description"].split())}
    assert set(identity_keys(original)) & set(identity_keys(copy))
    for changes in (
        {"location": "Bogotá"}, {"salary": "USD 120,000"}, {"description": "Different team and responsibilities"},
        {"url": "https://job-boards.greenhouse.io/other/jobs/5303899007"},
    ):
        assert set(identity_keys(original)).isdisjoint(identity_keys({**copy, **changes}))


def test_existing_reposts_reconcile_and_changed_requisition_can_return(monkeypatch):
    import os
    import pytest
    from rolewatch.store import (backfill_job_identities, db, enqueue_run, ingest_posting,
                                 initialize, posting_id, record_presence, record_status, version_posting)
    test_db = os.getenv("ROLEWATCH_TEST_DB_URL")
    if not test_db:
        pytest.skip("requires a disposable Postgres database")
    monkeypatch.setenv("DATABASE_URL", test_db)
    initialize()
    profile = {"facts": [], "languages": []}
    first = {"key": "first-copy-test", "company": "Acme", "title": "Data Engineer", "location": "Remote Brazil",
             "url": "https://job-boards.greenhouse.io/acme/jobs/1101",
             "description": "Maintain the production ingestion pipeline and the data platform. " * 6}
    second = {**first, "key": "second-copy-test", "url": "https://job-boards.greenhouse.io/acme/jobs/1102"}
    first_id, second_id = posting_id(first), posting_id(second)
    with db() as conn:
        run = enqueue_run(conn, "live")
        for posting in (first, second):
            version_posting(conn, posting, profile, "manual", run)
        record_status(conn, first_id, "Submitted")
        record_presence(conn, "acme-board", [second_id])
        backfill_job_identities(conn)
        backfill_job_identities(conn)
        assert conn.execute("SELECT duplicate_of FROM jobs WHERE id=%s", (second_id,)).fetchone()["duplicate_of"] == first_id
        assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (first_id,)).fetchone()["on_board"]
        assert ingest_posting(conn, second, profile, "manual", run) == (first_id, False, "tracked")
        updated = {**second, "description": "New team. " + second["description"]}
        assert ingest_posting(conn, updated, profile, "manual", run)[:2] == (second_id, True)
        assert conn.execute("SELECT duplicate_of FROM jobs WHERE id=%s", (second_id,)).fetchone()["duplicate_of"] is None
        conn.rollback()
