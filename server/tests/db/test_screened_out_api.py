from hashlib import sha256

import pytest
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.db


def test_screened_out_is_a_supported_browse_queue(api_client):
    response = api_client.get("/api/jobs/browse?queue=screened_out")
    assert response.status_code == 200
    assert response.json()["jobs"] == []


@pytest.fixture
def saved_recommendations(conn):
    from rolewatch.store import posting_id, save_profile

    profile = {"criteria": {"residence": "BR"}, "facts": [{"id": "one", "text": "Built data pipelines."}], "languages": []}
    save_profile(conn, profile)
    conn.execute("INSERT INTO employer_exclusions(name) VALUES ('geography blocked fixture') ON CONFLICT DO NOTHING")
    ids = {}
    for name, location, review, restored in (
        ("foreign", "China - Hong Kong", False, None),
        ("pending", "Slovakia - Bratislava", True, None),
        ("eligible", "Remote, Brazil", False, None),
        ("restored", "India - Bengaluru", False, {"restored_from": "screened_out"}),
        ("blocked", "Remote, Brazil", False, None),
    ):
        company = "Geography Blocked Fixture" if name == "blocked" else "Test"
        posting = {"key": f"fixture:{name}", "title": "Geography recovery", "company": company,
                   "url": "https://example.test/geography", "location": location, "location_scope": "unknown",
                   "description": "Build the production data platform.", "salary": "Not disclosed"}
        ids[name] = job_id = posting_id(posting)
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,restore_override)
                        VALUES (%s,'Geography recovery',%s,%s,%s,%s,%s)""",
                     (job_id, company, posting["url"], f"old-{job_id}", Jsonb(posting), Jsonb(restored) if restored else None))
        conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,%s,%s,%s,%s)",
                     (f"old-{job_id}", job_id, "review" if review else "complete",
                      Jsonb({"posting": posting, "profile": profile, "mode": "model"}),
                      Jsonb({"outcome": "needs_review" if review else "strong", "location_scope": "unknown"})))
        conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES (%s,'test')", (job_id,))
    return ids


def test_worker_recovery_screens_saved_foreign_recommendations(monkeypatch, conn, api_client, saved_recommendations):
    from contextlib import nullcontext
    from langgraph.checkpoint.memory import InMemorySaver
    from rolewatch import graph, worker

    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(graph, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(graph, "retrieve", lambda *_: [])
    ids = saved_recommendations
    worker.recover_work(conn)
    worker.recover_work(conn)
    queued = conn.execute("SELECT * FROM assessments WHERE job_id=ANY(%s) AND state='queued'",
                          (list(ids.values()),)).fetchall()
    assert {task["job_id"] for task in queued} == {ids["foreign"], ids["pending"], ids["eligible"]}

    def evaluate(state):
        location = state["input"]["posting"]["location"]
        remote = ({"status": "unknown", "quote": None, "source": None} if "Slovakia" in location else
                  {"status": "eligible" if location == "Remote, Brazil" else "excluded", "quote": location, "source": 0})
        return {"assessment": graph.result("strong", "Owns the production data platform."), "eligibility": {
            "remote": remote, "employer": {"country": None, "quote": None, "source": None},
        }}

    monkeypatch.setattr(graph, "evaluate", evaluate)
    screening = graph.build_graph(InMemorySaver())
    for task in queued:
        worker.process_assessment(task, screening)
    for queue, expected in [("review", {"eligible", "restored"}), ("screened_out", {"foreign", "pending"})]:
        rows = api_client.get(f"/api/jobs/browse?queue={queue}&q=Geography+recovery").json()["jobs"]
        assert {row["id"] for row in rows} == {ids[name] for name in expected}
    assert conn.execute("SELECT result->>'outcome' AS outcome FROM assessments WHERE version=%s",
                        (f"old-{ids['foreign']}",)).fetchone()["outcome"] == "strong"


def version_for(job_id):
    return sha256(job_id.encode()).hexdigest()


@pytest.fixture
def screened_jobs(conn):
    def add(job_id, *, scope="brazil", result=None, state="complete", review=None, demo=False, on_board=True):
        posting = {"location": "US only", "location_evidence": "Must live in the US", "location_scope": scope,
                   "raw": {"demo": demo}}
        conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting) VALUES (%s,'Restore regression role','Test','https://example.test',%s,%s)",
                     (job_id, version_for(job_id), Jsonb(posting)))
        conn.execute("INSERT INTO assessments(version,job_id,state,input,result,review) VALUES (%s,%s,%s,'{}',%s,%s)",
                     (version_for(job_id), job_id, state, Jsonb(result) if result else None, Jsonb(review) if review else None))
        conn.execute("INSERT INTO job_sources(job_id,source_id,on_board) VALUES (%s,'test',%s)", (job_id, on_board))

    add("geo", scope="excluded", state="queued")
    add("declined", result={"outcome": "excluded", "reviewed_by_user": True}, review={"decision": "decline"})
    add("offboard", result={"outcome": "excluded"}, on_board=False)
    add("demo", result={"outcome": "excluded", "reason": "No match"}, demo=True)
    add("oldverify", result={"outcome": "deferred", "reason": "Independent assessment did not establish a shared fit. Missing requirement", "evidence": [{"quote": "Positive match", "fact_ids": ["f"]}]})


def test_screened_queue_only_lists_restorable_jobs(api_client, screened_jobs):
    rows = api_client.get("/api/jobs/browse?queue=screened_out&title=Restore+regression+role").json()["jobs"]
    assert {r["id"] for r in rows} == {"geo", "oldverify"}
    geo = api_client.get("/api/jobs/geo").json()
    assert geo["reason"] and geo["evidence"][0]["quote"] == "Must live in the US"
    assert api_client.get("/api/jobs/oldverify").json()["evidence"] == []
    assert api_client.post("/api/jobs/declined/restore", json={"version": version_for("declined")}).status_code == 409
    assert api_client.post("/api/jobs/offboard/restore", json={"version": version_for("offboard")}).status_code == 409
    assert api_client.post("/api/jobs/demo/restore", json={"version": version_for("demo")}).status_code == 404
    assert api_client.post("/api/jobs/demo/restore?workspace=demo", json={"version": version_for("demo")}).status_code == 200
    assert api_client.post("/api/jobs/oldverify/restore", json={"version": version_for("oldverify")}).status_code == 200
    assert api_client.get("/api/jobs/oldverify").json()["restored_screening"]["evidence"] == []


def test_restore_undo_and_later_screening_preserve_the_original_evidence(conn, api_client, screened_jobs):
    assert api_client.post("/api/jobs/geo/restore", json={"version": "a" * 64}).status_code == 409
    body = {"version": version_for("geo")}
    restored = api_client.post("/api/jobs/geo/restore", json=body).json()
    assert restored["restored"] is True
    assert api_client.post("/api/jobs/geo/undo", json={**body, "decision_id": restored["decision_id"]}).json() == {"undone": True}
    assert api_client.get("/api/jobs/geo").json()["screened_out"] is True
    assert api_client.post("/api/jobs/geo/restore", json=body).json()["restored"] is True
    assert api_client.post("/api/jobs/geo/restore", json=body).json()["restored"] is True
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"geo"}
    snapshot = api_client.get("/api/jobs/geo").json()["restored_screening"]
    assert snapshot["version"] == body["version"] and snapshot["outcome"] == "excluded"
    assert snapshot["evidence"][0]["quote"] == "Must live in the US"
    next_version = "f" * 64
    conn.execute("UPDATE jobs SET current_version=%s WHERE id='geo'", (next_version,))
    conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,'geo','complete','{}',%s)",
                 (next_version, Jsonb({"outcome": "excluded", "reason": "Still excluded"})))
    assert api_client.get("/api/jobs/geo").json()["restored_screening"] == snapshot
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"geo"}
    assert api_client.post("/api/jobs/geo/restore", json=body).status_code == 409
    conn.execute("UPDATE job_sources SET on_board=false WHERE job_id='geo'")
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == set()
