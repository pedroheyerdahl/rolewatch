from hashlib import sha256

import pytest
from psycopg.types.json import Jsonb

def test_screened_out_is_a_supported_browse_queue(api_client):
    response = api_client.get("/api/jobs/browse?queue=screened_out")
    assert response.status_code == 200
    assert response.json()["jobs"] == []


def version_for(job_id):
    return sha256(job_id.encode()).hexdigest()


@pytest.fixture
def screened_jobs(conn):
    def add(job_id, *, scope="eligible", result=None, state="complete", review=None, demo=False, on_board=True):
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
    add("uncertain", result={"outcome": "needs_review", "reason": "Check the requirements.", "evidence": []})

    add("remote-unknown", scope="unknown", result={"outcome": "strong", "location_scope": "unknown",
        "uncertainties": ["Remote eligibility from your country of residence is unconfirmed."]})


def test_screened_queue_only_lists_restorable_jobs(api_client, screened_jobs):
    rows = api_client.get("/api/jobs/browse?queue=screened_out&title=Restore+regression+role").json()["jobs"]
    assert {r["id"] for r in rows} == {"geo"}
    geo = api_client.get("/api/jobs/geo").json()
    assert rows[0]["fit"] == geo["fit"] == {
        "role": "unclear", "requirements": "unknown", "location": "excluded", "pay": "unknown",
    }
    assert geo["reason"] and geo["evidence"][0]["quote"] == "Must live in the US"
    uncertain = api_client.get("/api/jobs/uncertain").json()
    assert uncertain["evidence"] == []
    assert uncertain["location_scope"] == "eligible"
    assert api_client.post("/api/jobs/declined/restore", json={"version": version_for("declined")}).status_code == 409
    assert api_client.post("/api/jobs/offboard/restore", json={"version": version_for("offboard")}).status_code == 409
    assert api_client.post("/api/jobs/demo/restore", json={"version": version_for("demo")}).status_code == 404
    assert api_client.post("/api/jobs/demo/restore?workspace=demo", json={"version": version_for("demo")}).status_code == 200
    assert api_client.post("/api/jobs/uncertain/restore", json={"version": version_for("uncertain")}).status_code == 409
    inbox = api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]
    assert {row["id"] for row in inbox} == {"uncertain", "remote-unknown"}
    assert api_client.get("/api/jobs/browse?queue=screened_out&status=Deferred").status_code == 422
    assert api_client.get("/api/jobs/remote-unknown").json()["uncertainties"] == [
        "Remote eligibility from your country of residence is unconfirmed."]


def test_restore_undo_and_later_screening_preserve_the_original_evidence(conn, api_client, screened_jobs):
    assert api_client.post("/api/jobs/geo/restore", json={"version": "a" * 64}).status_code == 409
    body = {"version": version_for("geo")}
    restored = api_client.post("/api/jobs/geo/restore", json=body).json()
    assert restored["restored"] is True
    assert api_client.post("/api/jobs/geo/undo", json={**body, "decision_id": restored["decision_id"]}).json() == {"undone": True}
    assert api_client.get("/api/jobs/geo").json()["screened_out"] is True
    assert api_client.post("/api/jobs/geo/restore", json=body).json()["restored"] is True
    assert api_client.post("/api/jobs/geo/restore", json=body).json()["restored"] is True
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"geo", "uncertain", "remote-unknown"}
    snapshot = api_client.get("/api/jobs/geo").json()["restored_screening"]
    assert snapshot["version"] == body["version"] and snapshot["outcome"] == "excluded"
    assert snapshot["evidence"][0]["quote"] == "Must live in the US"
    next_version = "f" * 64
    conn.execute("UPDATE jobs SET current_version=%s WHERE id='geo'", (next_version,))
    conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,'geo','complete','{}',%s)",
                 (next_version, Jsonb({"outcome": "excluded", "reason": "Still excluded"})))
    assert api_client.get("/api/jobs/geo").json()["restored_screening"] == snapshot
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"geo", "uncertain", "remote-unknown"}
    assert api_client.post("/api/jobs/geo/restore", json=body).status_code == 409
    conn.execute("UPDATE job_sources SET on_board=false WHERE job_id='geo'")
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"uncertain", "remote-unknown"}
