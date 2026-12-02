import pytest

pytestmark = pytest.mark.db


def test_history_status_and_screening_chronology(conn, api_client):
    from uuid import uuid4
    from psycopg.types.json import Jsonb
    from rolewatch import baseline

    old_run, new_run = uuid4(), uuid4()
    conn.execute("INSERT INTO runs(id,kind,created_at) VALUES (%s,'search','2025-01-01'),(%s,'search','2025-03-01')", (old_run, new_run))
    posting = {'description': 'Real evidence', 'location_scope': 'unknown', 'url': 'https://example.com/job', 'company': 'Acme'}
    suffix = uuid4().hex
    jobs = [(f'consider-{suffix}', 'Rejected'), (f'skip-{suffix}', 'Decided not to apply'),
            (f'import-{suffix}', 'Interviewing'), (f'undecided-{suffix}', 'Not applied yet')]
    before = baseline.history_summary(conn)
    for job, status in jobs:
        conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting,status) VALUES (%s,'Job','Acme','',%s,%s,%s)",
                     (job, f'{job}-new', Jsonb(posting), status))
    for job, outcome in [(jobs[0][0], 'excluded'), (jobs[1][0], 'strong')]:
        conn.execute("INSERT INTO application_events(job_id,status,recorded_at) VALUES (%s,%s,'2025-02-01')",
                     (job, 'Submitted' if job == jobs[0][0] else 'Decided not to apply'))
        for run, version, current_outcome in [(old_run, f'{job}-old', outcome), (new_run, f'{job}-new', 'plausible')]:
            conn.execute("INSERT INTO assessments(version,job_id,run_id,input,state,result) VALUES (%s,%s,%s,%s,'complete',%s)",
                         (version, job, run, Jsonb({'posting': posting, 'profile': {}, 'mode': 'model'}),
                          Jsonb({'outcome': current_outcome})))
    response = api_client.get('/api/baseline')
    assert response.status_code == 200
    history = response.json()['history']
    assert history['consider']['total'] == before['consider']['total'] + 2
    assert history['consider']['screened_out'] == before['consider']['screened_out'] + 1
    assert history['skip']['total'] == before['skip']['total'] + 1
    assert history['skip']['inbox'] == before['skip']['inbox'] + 1
    rows = baseline.history_replay_rows(conn)
    selected = {row['version'] for row in rows}
    assert f'{jobs[0][0]}-old' in selected and f'{jobs[0][0]}-new' not in selected
    assert api_client.post('/api/baseline').status_code == 405
    assert api_client.post('/api/baseline/label', json={}).status_code == 404
