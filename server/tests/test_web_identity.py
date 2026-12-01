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


def test_same_board_reposts_require_matching_advertised_terms():
    first = {'company': 'Acme', 'title': 'Data Engineer', 'location': 'Remote Brazil',
             'salary': 'USD 100,000', 'description': 'Build and operate reliable data pipelines. ' * 10,
             'url': 'https://job-boards.greenhouse.io/acme/jobs/1001'}
    second = {**first, 'url': 'https://job-boards.greenhouse.io/acme/jobs/1002',
              'description': '  '.join(first['description'].split())}
    assert set(identity_keys(first)) & set(identity_keys(second))
    for change in ({'location': 'Remote Argentina'}, {'salary': 'USD 120,000'},
                   {'description': 'A different job'},
                   {'url': 'https://job-boards.greenhouse.io/other/jobs/1002'}):
        assert set(identity_keys(first)).isdisjoint(identity_keys({**second, **change}))


def test_existing_reposts_preserve_tracked_history_and_presence(monkeypatch):
    import os
    import pytest
    from rolewatch.store import (backfill_job_identities, db, enqueue_run, ingest_posting,
                                 initialize, posting_id, record_presence, record_status, version_posting)
    test_db = os.getenv('ROLEWATCH_TEST_DB_URL')
    if not test_db:
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', test_db)
    initialize()
    first = {'key': 'copy-first', 'company': 'Acme', 'title': 'Data Engineer', 'location': 'Remote Brazil',
             'url': 'https://job-boards.greenhouse.io/acme/jobs/1001',
             'description': 'Build and operate reliable data pipelines. ' * 10}
    second = {**first, 'key': 'copy-second', 'url': 'https://job-boards.greenhouse.io/acme/jobs/1002'}
    first_id, second_id = posting_id(first), posting_id(second)
    profile = {'facts': [], 'languages': []}
    with db() as conn:
        run = enqueue_run(conn, 'live')
        for posting in (first, second):
            version_posting(conn, posting, profile, 'manual', run)
        record_status(conn, first_id, 'Submitted')
        record_status(conn, second_id, 'Incomplete')
        record_status(conn, second_id, 'Not applied yet')
        record_presence(conn, 'acme-board', [second_id])
        backfill_job_identities(conn)
        backfill_job_identities(conn)
        assert conn.execute('SELECT duplicate_of FROM jobs WHERE id=%s', (second_id,)).fetchone()['duplicate_of'] == first_id
        assert conn.execute('SELECT on_board FROM job_sources WHERE job_id=%s', (first_id,)).fetchone()['on_board']
        assert ingest_posting(conn, second, profile, 'manual', run) == (first_id, False, 'tracked')
        events = conn.execute('SELECT status FROM application_events WHERE job_id=%s ORDER BY id', (first_id,)).fetchall()
        assert [event['status'] for event in events] == ['Submitted', 'Incomplete', 'Not applied yet']
        changed = {**second, 'title': 'Principal Agent Engineer',
                   'description': 'Lead agent architecture and develop autonomous systems. ' * 10}
        assert ingest_posting(conn, changed, profile, 'manual', run)[:2] == (second_id, True)
        assert conn.execute('SELECT duplicate_of FROM jobs WHERE id=%s', (second_id,)).fetchone()['duplicate_of'] is None
        assert conn.execute('SELECT status FROM application_events WHERE job_id=%s ORDER BY id', (first_id,)).fetchall() == events
        conn.rollback()


def test_updated_requisition_keeps_identity_without_stale_copy_match(monkeypatch):
    import os
    import pytest
    from rolewatch.store import db, enqueue_run, ingest_posting, initialize
    test_db = os.getenv('ROLEWATCH_TEST_DB_URL')
    if not test_db:
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', test_db)
    initialize()
    first = {'key': 'update-first', 'company': 'Example', 'title': 'Data Engineer', 'location': 'Remote Brazil',
             'url': 'https://job-boards.greenhouse.io/example/jobs/2001',
             'description': 'Build and operate reliable data pipelines. ' * 10}
    updated = {**first, 'description': 'Manage a new team and design the warehouse. ' * 10}
    other = {**first, 'key': 'update-other', 'url': 'https://job-boards.greenhouse.io/example/jobs/2002'}
    with db() as conn:
        run = enqueue_run(conn, 'live')
        first_id = ingest_posting(conn, first, {'facts': [], 'languages': []}, 'manual', run)[0]
        assert ingest_posting(conn, updated, {'facts': [], 'languages': []}, 'manual', run)[0] == first_id
        assert ingest_posting(conn, other, {'facts': [], 'languages': []}, 'manual', run)[0] != first_id
        conn.rollback()


def test_reindex_prefers_tracked_copy_over_already_indexed_open_copy(monkeypatch):
    import os
    import pytest
    from rolewatch.store import (backfill_job_identities, db, enqueue_run, identity_keys,
                                 initialize, posting_id, record_status, version_posting)
    test_db = os.getenv('ROLEWATCH_TEST_DB_URL')
    if not test_db:
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', test_db)
    initialize()
    tracked = {'key': 'migration-tracked', 'company': 'Example', 'title': 'Engineer', 'location': 'Brazil',
               'url': 'https://job-boards.greenhouse.io/example/jobs/3001',
               'description': 'Build and operate reliable data pipelines. ' * 10}
    opened = {**tracked, 'key': 'migration-open', 'url': 'https://job-boards.greenhouse.io/example/jobs/3002'}
    with db() as conn:
        run = enqueue_run(conn, 'live')
        for posting in (tracked, opened):
            version_posting(conn, posting, {'facts': [], 'languages': []}, 'manual', run)
            conn.execute('UPDATE jobs SET identity_keys=%s WHERE id=%s', (identity_keys(posting), posting_id(posting)))
        record_status(conn, posting_id(tracked), 'Submitted')
        backfill_job_identities(conn)
        assert conn.execute('SELECT duplicate_of FROM jobs WHERE id=%s', (posting_id(tracked),)).fetchone()['duplicate_of'] is None
        assert conn.execute('SELECT duplicate_of FROM jobs WHERE id=%s', (posting_id(opened),)).fetchone()['duplicate_of'] == posting_id(tracked)
        conn.rollback()


def test_global_remote_reposts_override_office_labels_only_with_matching_eligibility():
    first = {'company': 'OrderYOYO', 'title': 'Data Engineer', 'location': 'Manchester',
             'location_scope': 'remote', 'salary': 'Up to £75,000 or local equivalent',
             'url': 'https://job-boards.greenhouse.io/orderyoyo/jobs/4001',
             'description': ('Remote · Quarterly team gatherings in one of our global offices. ' +
                             'Build and operate the data platform. ' * 10 +
                             'A salary of up to £75,000 per year (or local equivalent). '
                             'A remote role, with quarterly in-person gatherings at one of our global offices.')}
    second = {**first, 'location': 'Amsterdam', 'url': 'https://job-boards.greenhouse.io/orderyoyo/jobs/4002'}
    assert set(identity_keys(first)) & set(identity_keys(second))
    assert set(identity_keys(first)).isdisjoint(identity_keys({**second, 'location_scope': 'excluded'}))
    ordinary = {**first, 'description': 'Remote work available for the right candidate. ' * 10}
    assert set(identity_keys(ordinary)).isdisjoint(identity_keys({**ordinary, 'location': 'Amsterdam', 'url': second['url']}))


def test_repost_can_diverge_after_copy_match_and_backfill(monkeypatch):
    import os
    import pytest
    from rolewatch.store import (backfill_job_identities, db, enqueue_run, ingest_posting,
                                 initialize, posting_id, record_status)
    test_db = os.getenv('ROLEWATCH_TEST_DB_URL')
    if not test_db:
        pytest.skip('requires a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', test_db)
    initialize()
    first = {'key': 'repost-first', 'company': 'Acme', 'title': 'Data Engineer', 'location': 'Remote Brazil',
             'url': 'https://job-boards.greenhouse.io/acme/jobs/9101',
             'description': 'Build and operate reliable data pipelines. ' * 10}
    second = {**first, 'key': 'repost-second', 'url': 'https://job-boards.greenhouse.io/acme/jobs/9102'}
    changed = {**second, 'title': 'Principal Agent Engineer',
               'description': 'Lead agent architecture and develop autonomous systems. ' * 10}
    profile = {'facts': [], 'languages': []}
    with db() as conn:
        run = enqueue_run(conn, 'live')
        canonical, queued, _ = ingest_posting(conn, first, profile, 'manual', run)
        assert queued
        assert ingest_posting(conn, second, profile, 'manual', run)[:2] == (canonical, False)
        assert conn.execute('SELECT count(*) AS n FROM assessments WHERE job_id=%s', (canonical,)).fetchone()['n'] == 1
        record_status(conn, canonical, 'Submitted')
        backfill_job_identities(conn)
        backfill_job_identities(conn)
        alternate, queued, _ = ingest_posting(conn, changed, profile, 'manual', run)
        assert alternate == posting_id(second) and queued
        assert conn.execute('SELECT status FROM jobs WHERE id=%s', (canonical,)).fetchone()['status'] == 'Submitted'
        assert conn.execute('SELECT title FROM jobs WHERE id=%s AND duplicate_of IS NULL', (alternate,)).fetchone()['title'] == changed['title']
        conn.rollback()
