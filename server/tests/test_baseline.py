from rolewatch.baseline import replay_summary


def test_replay_summary_compares_same_labeled_items():
    rows = [
        {"label": "consider", "original_queue": "excluded", "current": "strong"},
        {"label": "consider", "original_queue": "inbox", "current": "deferred"},
        {"label": "consider", "original_queue": "excluded", "current": "unavailable"},
        {"label": "skip", "original_queue": "excluded", "current": "excluded"},
    ]
    summary = replay_summary(rows)
    assert summary["labeled_consider"] == 3
    assert summary["comparable_consider"] == 2
    assert summary["original_screened_out"] == summary["current_screened_out"] == 1
    assert summary["unavailable_consider"] == 1
    assert summary["good_roles_recovered"] == summary["good_roles_lost"] == 1


def test_replay_applies_current_rules_to_frozen_ats_fields(monkeypatch):
    from rolewatch.baseline import replay
    from rolewatch import collector, graph

    source = {"kind": "greenhouse", "name": "Employer", "url": "https://boards-api.greenhouse.io/v1/boards/example/jobs"}
    raw = {"id": 1, "title": "Engineer", "content": "Build data pipelines.",
           "absolute_url": "https://job-boards.greenhouse.io/example/jobs/1",
           "location": {"name": "Remote LATAM (excluding Brazil)"}}
    previous = {**collector._normalize(source, raw), "location_scope": "brazil"}
    envelope = {"baseline_source": source, "baseline_raw": raw, "posting": previous,
                "profile": {"facts": [], "languages": []}}
    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(graph, "evaluate", lambda *args: (_ for _ in ()).throw(AssertionError("Expected a location gate")))
    result = replay([{"stratum": "inbox", "label": "consider", "version": "sample",
                      "input": envelope}])
    assert result[0]["current"] == "excluded"
    assert previous["location_scope"] == "brazil"


def test_history_status_and_screening_chronology(monkeypatch):
    import os
    from contextlib import nullcontext
    from uuid import uuid4
    import pytest
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from psycopg.types.json import Jsonb
    from rolewatch import baseline
    from rolewatch.store import db, initialize

    url = os.getenv('ROLEWATCH_TEST_DB_URL')
    if not url:
        pytest.skip('Set ROLEWATCH_TEST_DB_URL to a disposable Postgres database')
    monkeypatch.setenv('DATABASE_URL', url)
    initialize()
    with db() as conn:
        monkeypatch.setattr(baseline, 'db', lambda: nullcontext(conn))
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
        app = FastAPI()
        app.include_router(baseline.router)
        client = TestClient(app)
        response = client.get('/api/baseline')
        assert response.status_code == 200
        history = response.json()['history']
        assert history['consider']['total'] == before['consider']['total'] + 2
        assert history['consider']['screened_out'] == before['consider']['screened_out'] + 1
        assert history['skip']['total'] == before['skip']['total'] + 1
        assert history['skip']['inbox'] == before['skip']['inbox'] + 1
        rows = baseline.history_replay_rows(conn)
        selected = {row['version'] for row in rows}
        assert f'{jobs[0][0]}-old' in selected and f'{jobs[0][0]}-new' not in selected
        assert client.post('/api/baseline').status_code == 405
        assert client.post('/api/baseline/label', json={}).status_code == 404
        conn.rollback()


def test_replay_can_apply_the_proposed_brief_to_frozen_postings(monkeypatch):
    from rolewatch.baseline import replay
    from rolewatch import graph

    posting = {"key": "fixture:job", "title": "Data Engineer", "company": "Employer",
               "url": "https://example.test/jobs/1", "description": "Build production data pipelines.",
               "location": "Remote worldwide", "required_languages": [], "salary": "Not disclosed"}
    old_profile = {"facts": [], "languages": [], "criteria": {"skills": ["Predictive modeling"]}}
    rows = [{"stratum": "inbox", "label": "skip", "version": "old",
             "input": {"posting": posting, "profile": old_profile}}]
    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(graph, "evaluate", lambda *_: (_ for _ in ()).throw(AssertionError("Expected pre-model screening")))
    assert replay(rows, criteria={"employer_preference": "exclude-local"})[0]["current"] == "deferred"
    assert old_profile["criteria"] == {"skills": ["Predictive modeling"]}
