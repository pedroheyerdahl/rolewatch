from contextlib import contextmanager

from fastapi.testclient import TestClient

from rolewatch import api


class EmptyConnection:
    def execute(self, sql, params):
        return self

    def fetchone(self):
        return {"jobs": [], "total": 0, "totals": {}, "facets": []}


def test_screened_out_is_a_supported_browse_queue(monkeypatch):
    @contextmanager
    def db():
        yield EmptyConnection()

    monkeypatch.setattr(api, "db", db)
    response = TestClient(api.app).get("/api/jobs/browse?queue=screened_out")
    assert response.status_code == 200
    assert response.json()["jobs"] == []


def test_screening_stage_follows_the_last_completed_step():
    from rolewatch.worker import screening_stage

    assert screening_stage({"result": {"outcome": "excluded"}}) == "eligibility"
    assert screening_stage({"assessment": {}, "result": {"outcome": "excluded"}}) == "assessment"


def test_worker_recovery_screens_saved_foreign_recommendations(monkeypatch):
    import os
    from contextlib import nullcontext
    import pytest
    from langgraph.checkpoint.memory import InMemorySaver
    from psycopg.types.json import Jsonb
    from rolewatch import graph, worker
    from rolewatch.store import db, initialize, posting_id, save_profile

    if not os.getenv("ROLEWATCH_TEST_DB_URL"):
        pytest.skip("requires a disposable Postgres database")
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    initialize()
    with db() as conn:
        monkeypatch.setattr(api, "db", lambda: nullcontext(conn))
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        monkeypatch.setattr(graph, "db", lambda: nullcontext(conn))
        monkeypatch.setattr(graph, "retrieve", lambda *_: [])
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
        client = TestClient(api.app)
        for queue, expected in [("review", {"eligible", "restored"}), ("screened_out", {"foreign", "pending"})]:
            rows = client.get(f"/api/jobs/browse?queue={queue}&q=Geography+recovery").json()["jobs"]
            assert {row["id"] for row in rows} == {ids[name] for name in expected}
        assert conn.execute("SELECT result->>'outcome' AS outcome FROM assessments WHERE version=%s",
                            (f"old-{ids['foreign']}",)).fetchone()["outcome"] == "strong"
        conn.rollback()


def test_restore_database_contract(monkeypatch):
    import os
    from contextlib import nullcontext
    import pytest
    from psycopg.types.json import Jsonb
    from rolewatch.store import db, initialize

    if not os.getenv("ROLEWATCH_TEST_DB_URL"):
        pytest.skip("requires a disposable Postgres database")
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    version = "a" * 64
    with db() as conn:
        monkeypatch.setattr(api, "db", lambda: nullcontext(conn))
        def add(job_id, *, scope="brazil", result=None, state="complete", review=None, demo=False, on_board=True):
            posting = {"location": "US only", "location_evidence": "Must live in the US", "location_scope": scope,
                       "raw": {"demo": demo}}
            conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting) VALUES (%s,'Restore regression role','Test','https://example.test',%s,%s)",
                         (job_id, version, Jsonb(posting)))
            conn.execute("INSERT INTO assessments(version,job_id,state,input,result,review) VALUES (%s,%s,%s,'{}',%s,%s)",
                         (version_for(job_id), job_id, state, Jsonb(result) if result else None, Jsonb(review) if review else None))
            conn.execute("UPDATE jobs SET current_version=%s WHERE id=%s", (version_for(job_id), job_id))
            conn.execute("INSERT INTO job_sources(job_id,source_id,on_board) VALUES (%s,'test',%s)", (job_id, on_board))
        def version_for(job_id):
            import hashlib
            return hashlib.sha256(job_id.encode()).hexdigest()
        add("geo", scope="excluded", state="queued")
        add("declined", result={"outcome": "excluded", "reviewed_by_user": True}, review={"decision": "decline"})
        add("offboard", result={"outcome": "excluded"}, on_board=False)
        add("demo", result={"outcome": "excluded", "reason": "No match"}, demo=True)
        add("oldverify", result={"outcome": "deferred", "reason": "Independent assessment did not establish a shared fit. Missing requirement", "evidence": [{"quote": "Positive match", "fact_ids": ["f"]}]})
        client = TestClient(api.app)
        rows = client.get("/api/jobs/browse?queue=screened_out&title=Restore+regression+role").json()["jobs"]
        assert {r["id"] for r in rows} == {"geo", "oldverify"}
        geo = client.get("/api/jobs/geo").json()
        assert geo["reason"] and geo["evidence"][0]["quote"] == "Must live in the US"
        assert client.get("/api/jobs/oldverify").json()["evidence"] == []
        assert client.post("/api/jobs/declined/restore", json={"version": version_for("declined")}).status_code == 409
        assert client.post("/api/jobs/offboard/restore", json={"version": version_for("offboard")}).status_code == 409
        assert client.post("/api/jobs/demo/restore", json={"version": version_for("demo")}).status_code == 404
        assert client.post("/api/jobs/demo/restore?workspace=demo", json={"version": version_for("demo")}).status_code == 200
        assert client.post("/api/jobs/oldverify/restore", json={"version": version_for("oldverify")}).status_code == 200
        assert client.get("/api/jobs/oldverify").json()["restored_screening"]["evidence"] == []
        assert client.post("/api/jobs/geo/restore", json={"version": version}).status_code == 409
        body = {"version": version_for("geo")}
        restored = client.post("/api/jobs/geo/restore", json=body).json()
        assert restored["restored"] is True
        assert client.post("/api/jobs/geo/undo", json={**body, "decision_id": restored["decision_id"]}).json() == {"undone": True}
        assert client.get("/api/jobs/geo").json()["screened_out"] is True
        assert client.post("/api/jobs/geo/restore", json=body).json()["restored"] is True
        assert client.post("/api/jobs/geo/restore", json=body).json()["restored"] is True
        assert {r["id"] for r in client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"geo", "oldverify"}
        snapshot = client.get("/api/jobs/geo").json()["restored_screening"]
        assert snapshot["version"] == body["version"] and snapshot["outcome"] == "excluded"
        assert snapshot["evidence"][0]["quote"] == "Must live in the US"
        next_version = "f" * 64
        conn.execute("UPDATE jobs SET current_version=%s WHERE id='geo'", (next_version,))
        conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,'geo','complete','{}',%s)",
                     (next_version, Jsonb({"outcome": "excluded", "reason": "Still excluded"})))
        assert client.get("/api/jobs/geo").json()["restored_screening"] == snapshot
        assert {r["id"] for r in client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"geo", "oldverify"}
        assert client.post("/api/jobs/geo/restore", json=body).status_code == 409
        conn.execute("UPDATE job_sources SET on_board=false WHERE job_id='geo'")
        assert {r["id"] for r in client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"oldverify"}
        conn.rollback()
