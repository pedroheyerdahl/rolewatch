from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.types.json import Jsonb

from rolewatch import api, graph, store, worker
from tests.screening_cases import DEMO_PROFILE, screening_postings


def test_search_resumes_saved_review_and_preserves_application_history(disposable_database, monkeypatch):
    def evaluate(state):
        if state["input"]["posting"]["key"] == "ambiguous":
            card = graph.result("needs_review", "Brazil eligibility is unconfirmed.")
            card["review_question"] = "Can you work from the employer's hiring location?"
        else:
            card = graph.result("strong", "The role matches the search brief.")
        return {"assessment": card, "eligibility": {
            "remote": {"status": "unknown", "quote": None, "source": None},
            "employer": {"country": None, "quote": None, "source": None},
        }}

    postings = [job for job in screening_postings() if job["key"] in ("agent", "ambiguous")]
    ids = {job["key"]: store.posting_id(job) for job in postings}
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(graph, "evaluate", evaluate)
    monkeypatch.setattr(worker, "discovery_run", lambda _: None)
    monkeypatch.setattr(worker, "collect", lambda _: postings)
    monkeypatch.setattr(worker, "triage_titles", lambda *_: set())

    with TestClient(api.app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        with store.db() as conn:
            store.save_profile(conn, DEMO_PROFILE)
            store.add_source(conn, "Example", "lever", "https://api.lever.co/v0/postings/example")

        def drain():
            with PostgresSaver.from_conn_string(store.database_url()) as saver:
                worker.prepare_workspace(saver)
                screening = graph.build_graph(saver)
                while worker.work_once(pool, screening):
                    pass

        def detail(key):
            return client.get(f"/api/jobs/{ids[key]}").json()

        with monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            old.setattr(worker, "POLICY", store.POLICY)
            search = client.post("/api/runs", json={"kind": "search"})
            assert search.status_code == 202
            run_id = search.json()["id"]
            drain()
        paused = detail("ambiguous")
        assert paused["review_question"]
        # Leave an automatic check in the same run while the user keeps a reviewed job.
        with store.db() as conn:
            conn.execute("UPDATE assessments SET state='queued' WHERE job_id=%s", (ids["agent"],))
            conn.execute("UPDATE runs SET state='screening',finished_at=NULL WHERE id=%s", (run_id,))
        assert client.put(f"/api/runs/{run_id}/screening", json={"paused": True}).status_code == 200
        response = client.post(f"/api/jobs/{ids['ambiguous']}/review", json={
            "decision": "accept", "version": paused["version"],
        })
        assert response.status_code == 200
        assert ids["ambiguous"] in [job["id"] for job in client.get("/api/jobs/browse?queue=review").json()["jobs"]]
        assert client.get("/api/runs/latest").json()["watching"]
        with store.db() as conn:
            # The worker exits after claiming the answer, before resuming the graph.
            task, = worker.claim_assessments(conn)
            assert task["version"] == paused["version"]
        assert client.post(f"/api/runs/{run_id}/cancel").status_code == 200
        assert client.get("/api/runs/latest").json()["watching"]
        drain()
        accepted = detail("ambiguous")
        assert accepted["outcome"] == "plausible" and not accepted["review_question"]

        assert client.put(f"/api/jobs/{ids['agent']}/application", json={"status": "Submitted"}).status_code == 200
        submitted_at = detail("agent")["status_changed_at"]
        assert submitted_at
        legacy = {**postings[0], "key": "web:example.test:legacy", "location": "San Francisco, United States"}
        legacy_id = store.posting_id(legacy)
        with store.db() as conn, monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            assert store.version_posting(conn, legacy, DEMO_PROFILE, run_id)
            store.record_presence(conn, "web:legacy", [legacy_id])
            conn.execute("UPDATE assessments SET state='complete', result=%s WHERE job_id=%s",
                         (Jsonb({"outcome": "strong", "location_scope": "unknown"}), legacy_id))
        old_version = client.get(f"/api/jobs/{legacy_id}").json()["version"]
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        drain()
        assert client.get("/api/runs").json()[0]["new_versions"] == 1
        rechecked = client.get(f"/api/jobs/{legacy_id}").json()
        assert rechecked["version"] != old_version and rechecked["location"] == legacy["location"]
        assert detail("ambiguous")["version"] == accepted["version"]
        tracked = detail("agent")
        assert (tracked["status"], tracked["status_changed_at"]) == ("Submitted", submitted_at)
