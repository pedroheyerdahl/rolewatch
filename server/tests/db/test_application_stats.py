from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, UTC
from threading import Event

import pytest
from fastapi.testclient import TestClient

from rolewatch import api, application_stats, store
from rolewatch.content_hash import digest
from tests.search_fixtures import stored_job


def add_job(conn, job_id, *, title="Data Engineer", status=None, description="Build pipelines in Python."):
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,description_digest,status)
        VALUES (%s,%s,'Example','https://example.test',%s,%s,%s,%s)""",
        (job_id, title, digest(job_id), *stored_job(conn, {"description": description}), status or "Not applied yet"))
    if status is None:
        store.record_status(conn, job_id, "Submitted")


def test_flow_uses_current_application_history_and_keeps_undated_imports(conn, api_client):
    today = datetime.now(UTC)
    add_job(conn, "active")
    store.record_status(conn, "active", "Technical interview")
    store.record_status(conn, "active", "Not applied yet")
    store.record_status(conn, "active", "Submitted")
    add_job(conn, "rejected")
    store.record_status(conn, "rejected", "Rejected", closed_at_stage="Recruiter screen")
    conn.execute("UPDATE application_events SET recorded_at=%s WHERE job_id='active'", (today - timedelta(days=2),))
    conn.execute("UPDATE application_events SET recorded_at=%s WHERE job_id='rejected'", (today - timedelta(days=1),))
    add_job(conn, "old")
    store.record_status(conn, "old", "Offer")
    conn.execute("UPDATE application_events SET recorded_at=%s WHERE job_id='old'", (today - timedelta(days=60),))
    add_job(conn, "imported", status="Stage unknown")
    add_job(conn, "skipped", status="Decided not to apply")
    add_job(conn, "duplicate", status="Submitted")
    conn.execute("UPDATE jobs SET duplicate_of='active' WHERE id='duplicate'")

    response = api_client.get("/api/stats/applications?days=30")
    assert response.status_code == 200
    report = response.json()
    assert report["applications"] == 2
    assert report["undated"] == 1
    assert report["interview_or_later"] == 0
    assert report["flow"] == [
        {"stage": "Submitted", "counts": [1, 0, 0, 0]},
        {"stage": "Recruiter screen", "counts": [0, 1, 0, 0]},
    ]
    assert len(report["volume"]) == 30
    assert report["volume"][0] == {"date": (today.date() - timedelta(days=29)).isoformat(), "count": 0}
    assert report["volume"][-3:] == [
        {"date": (today.date() - timedelta(days=2)).isoformat(), "count": 1},
        {"date": (today.date() - timedelta(days=1)).isoformat(), "count": 1},
        {"date": today.date().isoformat(), "count": 0},
    ]
    last_90 = api_client.get("/api/stats/applications?days=90").json()["volume"]
    assert len(last_90) == 90
    all_time = api_client.get("/api/stats/applications?days=all").json()
    assert len(all_time["volume"]) == 61
    assert all_time["volume"][0] == {"date": (today.date() - timedelta(days=60)).isoformat(), "count": 1}
    assert last_90[-61:] == all_time["volume"]
    assert all_time["applications"] == 4
    assert all_time["interview_or_later"] == all_time["offers"] == 1
    assert all_time["flow"][-1] == {"stage": "Stage unknown", "counts": [0, 0, 0, 1]}


def test_skill_report_keeps_verified_results_and_retries_only_pending_postings(conn, api_client, monkeypatch):
    facts = [{"id": "python", "text": "Built Python ingestion tools."},
             {"id": "k8s", "text": "Deployed internal tools with Kubernetes."}]
    store.save_profile(conn, {"facts": facts, "languages": []})
    add_job(conn, "j1", title="Senior Data Engineer",
            description="Build pipelines in Python. Deploy services to Kubernetes.")
    add_job(conn, "j2", title="sr. data engineer", description="Develop Python and administer K8s clusters.")
    store.record_status(conn, "j2", "Interviewing")
    add_job(conn, "empty", title="Sr Data Engineer", description="Work with our team.")
    add_job(conn, "undocumented", title="Senior Data Engineer", description="")
    add_job(conn, "ignored", status="Not applied yet")
    calls = []

    def finding(name, quote, *, source=None, fact=None, suggestion=None):
        return {"name": name, "source_name": source or name, "quote": quote,
                "fit": "documented" if fact else "missing", "fact_ids": [fact] if fact else [],
                "suggestion": suggestion}

    def model(_model, _prompt, payload, *, step):
        ids = {job["id"] for job in payload["postings"]}
        calls.append(ids)
        quote = "Develop Python and administer K8s clusters."
        skills = {
            "empty": [],
            "j1": [finding("Python", "Build pipelines in Python.", fact="python"),
                   finding("Kubernetes", "Deploy services to Kubernetes.", fact="k8s"),
                   finding("Rust", "Use Rust.")],
            "j2": [finding("Python", "Develop in Python.")] if len(calls) == 1 else [
                finding("python", quote, fact="python"),
                finding("Kubernetes", quote, source="K8s", fact="invented",
                        suggestion="Demonstrate cluster administration."),
            ],
        }
        return {"postings": [{"id": job_id, "skills": skills[job_id]} for job_id in ids]}

    monkeypatch.setattr(application_stats, "structured_model", lambda *args, **kwargs: None)
    monkeypatch.setattr(application_stats, "invoke_openai", model)
    url = "/api/stats/skills?days=90"
    assert api_client.get(url).json()["all"] == {"applications": 4, "available": 3, "analyzed": 0, "skills": []}
    assert api_client.post(url).json()["analysis_error"]
    partial = api_client.get(url).json()["all"]
    assert partial["analyzed"] == 2
    assert {skill["name"] for skill in partial["skills"]} == {"Python", "Kubernetes"}
    assert api_client.post(url).json() == {"saved": 1, "more": False, "analysis_error": None}
    report = api_client.get(url).json()
    assert report["all"]["analyzed"] == 3
    assert [(role["title"], role["applications"]) for role in report["roles"]] == [("Senior Data Engineer", 4)]
    kubernetes, python = report["all"]["skills"]
    assert (python["name"], python["postings"], python["fit"], python["profile_evidence"]) == (
        "Python", 2, "documented", [facts[0]["text"]],
    )
    assert (kubernetes["name"], kubernetes["postings"], kubernetes["fit"], kubernetes["examples"][0]["title"]) == (
        "Kubernetes", 2, "partial", "sr. data engineer",
    )
    assert kubernetes["profile_evidence"] == [facts[1]["text"]]
    assert kubernetes["suggestion"] == "Demonstrate cluster administration."
    assert api_client.post(url).json() == {"saved": 0, "more": False, "analysis_error": None}
    assert calls == [{"j1", "j2", "empty"}, {"j2"}]
    store.save_profile(conn, {"facts": facts, "languages": [], "missing_skills": ["Python"]})
    assert api_client.get(url).json()["all"]["analyzed"] == 0
    assert api_client.post(url).json() == {"saved": 3, "more": False, "analysis_error": None}
    python = next(skill for skill in api_client.get(url).json()["all"]["skills"] if skill["id"] == "python")
    assert (python["fit"], python["profile_evidence"]) == ("missing", [])
    conn.execute("UPDATE jobs SET description_digest=%s WHERE id='j1'",
                 stored_job(conn, {"description": "Build pipelines in Go."})[1:])
    assert api_client.get(url).json()["all"]["analyzed"] == 2


def test_undoing_a_skip_preserves_the_original_application_cohort(conn, api_client):
    add_job(conn, "undo-skip")
    store.record_status(conn, "undo-skip", "Technical interview")
    conn.execute("UPDATE application_events SET recorded_at=now()-interval '60 days' WHERE job_id='undo-skip'")
    version = digest("undo-skip")
    skipped = api_client.post("/api/jobs/undo-skip/skip", json={"version": version, "expected_status": "Technical interview"})
    assert skipped.status_code == 200
    restored = api_client.post("/api/jobs/undo-skip/undo", json={"version": version, "decision_id": skipped.json()["decision_id"]})
    assert restored.status_code == 200
    assert api_client.get("/api/stats/applications?days=30").json()["applications"] == 0
    assert api_client.get("/api/stats/applications?days=90").json()["interview_or_later"] == 1


@pytest.mark.parametrize(("outcome", "closing_stages", "reopened_stage", "furthest"), [
    ("Rejected", ("Offer",), "Interviewing", "Offer"),
    ("Rejected", ("Offer", "Recruiter screen"), "Technical interview", "Interview"),
    ("Declined", ("Submitted",), "Final interview", "Interview"),
])
def test_reopened_application_keeps_the_recorded_closing_stage(
    conn, api_client, outcome, closing_stages, reopened_stage, furthest,
):
    add_job(conn, "reopened")
    path = "/api/jobs/reopened/application"
    for stage in closing_stages:
        assert api_client.patch(path, json={"status": outcome, "closed_at_stage": stage}).status_code == 200
    assert api_client.patch(path, json={"status": reopened_stage, "expected_status": outcome}).status_code == 200
    report = api_client.get("/api/stats/applications").json()
    assert report["offers"] == int(furthest == "Offer")
    assert report["flow"] == [{"stage": furthest, "counts": [1, 0, 0, 0]}]


def test_overlapping_skill_reports_only_call_the_model_once(workspace_database, monkeypatch):
    with store.db() as conn:
        store.save_profile(conn, {"facts": [{"id": "python", "text": "Built Python pipelines."}], "languages": []})
        add_job(conn, "pending")
    entered = Event()
    finish = Event()
    calls = []

    def model(_model, _prompt, payload, *, step):
        calls.append(payload)
        if len(calls) == 1:
            entered.set()
            assert finish.wait(timeout=5)
        return {"postings": [{"id": "pending", "skills": []}]}

    monkeypatch.setattr(application_stats, "structured_model", lambda *args, **kwargs: None)
    monkeypatch.setattr(application_stats, "invoke_openai", model)
    client = TestClient(api.app)
    url = "/api/stats/skills"
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, f"{url}?days=90")
        try:
            assert entered.wait(timeout=5)
            overlapping = client.post(f"{url}?days=all")
        finally:
            finish.set()
        assert first.result().json() == {"saved": 1, "more": False, "analysis_error": None}
    assert overlapping.status_code == 409
    assert client.post(f"{url}?days=all").json() == {"saved": 0, "more": False, "analysis_error": None}
    assert client.get(url).json()["all"]["analyzed"] == 1
    assert len(calls) == 1
