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
    assert screening_stage({"first": {}, "result": {"outcome": "excluded"}}) == "assessment"
    assert screening_stage({"first": {}, "verification": {}, "result": {"outcome": "deferred"}}) == "verification"


def test_disagreement_evidence_comes_from_the_verifier(monkeypatch):
    from rolewatch import graph

    first = graph.result("strong", "Good match", [{"quote": "Build data pipelines", "fact_ids": ["f"]}])
    second = graph.result("excluded", "Requires office attendance", [{"quote": "Five days in office", "fact_ids": []}])
    monkeypatch.setattr(graph, "evaluate", lambda *args: (second, {"model_calls": 0, "input_tokens": 0, "output_tokens": 0}))
    result = graph.verify({"first": first, "input": {"mode": "fixture"}, "profile_facts": []})["result"]
    assert result["outcome"] == "deferred"
    assert result["evidence"] == [{"quote": "Five days in office", "fact_ids": []}]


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
