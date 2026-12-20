def test_skip_rejects_a_stale_version(conn, api_client):
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                    VALUES ('example','Role','Example','https://example.test',%s,'{}')""", ("b" * 64,))
    response = api_client.post('/api/jobs/example/skip', json={"version": "a" * 64, "reason": "work-mismatch"})
    assert response.status_code == 409
    assert conn.execute("SELECT status FROM jobs WHERE id='example'").fetchone()['status'] == 'Not applied yet'


def test_decisions_and_undo_preserve_later_actions(conn, api_client):
    from psycopg.types.json import Jsonb
    version = 'd' * 64
    level_quote = 'This is a mid-level individual contributor role.'
    result = {'outcome': 'strong', 'reason': 'Good fit', 'evidence': [{'quote': 'SQL', 'fact_ids': []}],
              'role_level': {'level': 'mid', 'quote': level_quote}}
    conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting) VALUES ('decision-test','Role','Company','https://example.test',%s,%s)", (version, Jsonb({'raw': {}})))
    conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,'decision-test','complete','{}',%s)", (version, Jsonb(result)))
    click = '/api/jobs/decision-test/posting-click'
    assert api_client.patch(click, json={'action': 'open'}).status_code == 200
    skip = api_client.post('/api/jobs/decision-test/skip', json={'version': version, 'reason': 'target-level-mismatch'}).json()
    skipped, = api_client.get('/api/jobs/browse?queue=skipped').json()['jobs']
    assert skipped['skip_reason'] == 'target-level-mismatch'
    assert api_client.patch(click, json={'action': 'open'}).status_code == 404
    feedback = api_client.get('/api/screening-feedback').json()['entries'][0]
    assert feedback['reason'] == 'target-level-mismatch'
    assert [item['quote'] for item in feedback['evidence']['evidence']] == ['SQL', level_quote]
    restore = api_client.post('/api/jobs/decision-test/restore', json={'version': version, 'reason': 'changed-mind'}).json()
    assert api_client.get('/api/jobs/decision-test').json()['posting_clicked_at'] is None
    assert api_client.post('/api/jobs/decision-test/undo', json={'version': version, 'decision_id': skip['decision_id']}).status_code == 409
    assert api_client.post('/api/jobs/decision-test/undo', json={'version': version, 'decision_id': restore['decision_id']}).status_code == 200
    assert conn.execute("SELECT status FROM jobs WHERE id='decision-test'").fetchone()['status'] == 'Decided not to apply'
    skipped, = api_client.get('/api/jobs/browse?queue=skipped').json()['jobs']
    assert skipped['skip_reason'] == 'target-level-mismatch'
    assert [entry['reason'] for entry in api_client.get('/api/screening-feedback').json()['entries']
            if entry['job_id'] == 'decision-test'] == ['target-level-mismatch']

    assert api_client.post('/api/jobs/decision-test/restore', json={'version': version}).status_code == 200
    assert api_client.post('/api/jobs/decision-test/skip', json={'version': version}).status_code == 200
    skipped, = api_client.get('/api/jobs/browse?queue=skipped').json()['jobs']
    assert skipped['skip_reason'] == ''


def test_restoring_skipped_history_surfaces_it_without_a_live_source_or_assessment(conn, api_client):
    from psycopg.types.json import Jsonb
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
        restored = api_client.post(f'/api/jobs/{job_id}/restore', json={'version': version, 'reason': ''})
        assert restored.status_code == 200, restored.text
        detail = api_client.get(f'/api/jobs/{job_id}').json()
        assert detail['restored_screening']['restored_from'] == 'skipped'
        assert detail['has_live_source'] == live
        assert detail['has_current_assessment'] == assessed
        ids = {job['id'] for job in api_client.get('/api/jobs/browse?queue=review').json()['jobs']}
        assert job_id in ids
        totals = api_client.get('/api/jobs/metadata?scope=queues').json()['totals']
        assert totals == {'review': 1, 'applications': 0, 'screened_out': 0, 'skipped': index}
        undone = api_client.post(f'/api/jobs/{job_id}/undo', json={'version': version, 'decision_id': restored.json()['decision_id']})
        assert undone.status_code == 200, undone.text
        assert api_client.get(f'/api/jobs/{job_id}').json()['status'] == 'Decided not to apply'
        assert job_id not in {job['id'] for job in api_client.get('/api/jobs/browse?queue=review').json()['jobs']}


def test_skipped_restore_preserves_screening_snapshot_and_offboard_screened_restore(conn, api_client):
    from psycopg.types.json import Jsonb
    version = 'a' * 64
    snapshot = {'version': version, 'outcome': 'excluded', 'reason': 'Location', 'screening_criterion': 'location',
                'avoided_duty': None, 'evidence': [], 'screening_stage': 'geography'}
    conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting,status,restore_override) VALUES ('history-screened','Role','Company','https://example.test',%s,%s,'Decided not to apply',%s)", (version, Jsonb({'raw': {}}), Jsonb(snapshot)))
    restore = api_client.post('/api/jobs/history-screened/restore', json={'version': version, 'reason': ''}).json()
    assert api_client.get('/api/jobs/history-screened').json()['restored_screening'] == {**snapshot, 'restored_from': 'skipped'}
    assert 'history-screened' in {job['id'] for job in api_client.get('/api/jobs/browse?queue=review').json()['jobs']}
    assert api_client.post('/api/jobs/history-screened/undo', json={'version': version, 'decision_id': restore['decision_id']}).status_code == 200
    assert api_client.get('/api/jobs/history-screened').json()['restored_screening'] == {**snapshot, 'restored_from': None}
    conn.execute("UPDATE jobs SET status='Not applied yet' WHERE id='history-screened'")
    assert 'history-screened' not in {job['id'] for job in api_client.get('/api/jobs/browse?queue=review').json()['jobs']}


def test_restoring_a_skipped_job_requires_unblocking_its_employer(conn, api_client):
    version = 'a' * 64
    conn.execute("""INSERT INTO jobs(id,title,company,employer_key,url,current_version,posting,status)
        VALUES ('blocked-job','Role','Globex','globex','https://example.test',%s,'{}',
                'Decided not to apply')""", (version,))
    company = {'name': 'Globex'}
    assert api_client.put('/api/companies/block', json={**company, 'blocked': True}).status_code == 200
    restore = '/api/jobs/blocked-job/restore'
    response = api_client.post(restore, json={'version': version})
    assert response.status_code == 409
    assert response.json()['detail'] == 'Unblock this employer in Search preferences before restoring the job.'
    skipped, = api_client.get('/api/jobs/browse?queue=skipped').json()['jobs']
    assert skipped['id'] == 'blocked-job'
    assert api_client.put('/api/companies/block', json={**company, 'blocked': False}).status_code == 200
    assert api_client.post(restore, json={'version': version}).status_code == 200
    restored, = api_client.get('/api/jobs/browse?queue=review').json()['jobs']
    assert restored['id'] == 'blocked-job'
