from hashlib import sha256

import pytest
from psycopg.types.json import Jsonb

from tests.search_fixtures import record_absences, record_presence


def test_screened_out_is_a_supported_browse_queue(api_client):
    response = api_client.get("/api/jobs/browse?queue=screened_out")
    assert response.status_code == 200
    assert response.json()["jobs"] == []


def version_for(job_id):
    return sha256(job_id.encode()).hexdigest()


@pytest.fixture
def screened_jobs(conn):
    def add(job_id, *, result=None, state="complete", on_board=True):
        posting = {"location": "US only", "location_evidence": "Must live in the US", "raw": {}}
        conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting) VALUES (%s,'Restore regression role','Test','https://example.test',%s,%s)",
                     (job_id, version_for(job_id), Jsonb(posting)))
        conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,%s,%s,'{}',%s)",
                     (version_for(job_id), job_id, state, Jsonb(result) if result else None))
        if on_board:
            record_presence(conn, [job_id])

    evidence = {"quote": "Must live in the US", "fact_ids": [], "source_url": "https://example.test"}
    add("geo", result={"outcome": "excluded", "reason": "The posting rules out work from your country of residence.",
                       "evidence": [evidence], "remote_evidence": evidence, "location_scope": "excluded",
                       "screening_criterion": "residence", "screening_stage": "board_facts"})
    add("offboard", result={"outcome": "excluded"}, on_board=False)
    add("uncertain", result={"outcome": "needs_review", "reason": "Check the requirements.", "evidence": []})
    conn.execute("UPDATE jobs SET surfaced_at=now() WHERE id='uncertain'")
    return add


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
    assert api_client.post("/api/jobs/offboard/restore", json={"version": version_for("offboard")}).status_code == 409
    assert api_client.post("/api/jobs/uncertain/restore", json={"version": version_for("uncertain")}).status_code == 409
    inbox = api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]
    assert {row["id"] for row in inbox} == {"uncertain"}
    assert api_client.get("/api/jobs/browse?queue=screened_out&status=Deferred").status_code == 422


@pytest.mark.parametrize("state,previous,counted", [
    ("queued", "excluded", 1), ("superseded", "excluded", 1), ("cancelled", "excluded", 1),
    ("queued", "strong", 0), ("queued", None, 0), ("complete", "excluded", 0),
])
def test_the_screened_out_count_follows_the_displayed_result(conn, api_client, screened_jobs, state, previous, counted):
    screened_jobs("rechecked", state=state, result={"outcome": "strong"} if state == "complete" else None)
    if previous:
        conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES ('earlier','rechecked','complete','{}',%s)",
                     (Jsonb({"outcome": previous}),))
        conn.execute("UPDATE jobs SET previous_assessment_version='earlier' WHERE id='rechecked'")
    totals = api_client.get("/api/jobs/metadata?scope=queues").json()["totals"]
    listed = api_client.get("/api/jobs/browse?queue=screened_out").json()["jobs"]
    assert totals["screened_out"] == len(listed) == 1 + counted  # "geo" is the other one.


def test_restore_undo_and_later_screening_preserve_the_original_evidence(conn, api_client, screened_jobs):
    assert api_client.post("/api/jobs/geo/restore", json={"version": "a" * 64}).status_code == 409
    body = {"version": version_for("geo")}
    restored = api_client.post("/api/jobs/geo/restore", json=body).json()
    assert restored["restored"] is True
    assert api_client.post("/api/jobs/geo/undo", json={**body, "decision_id": restored["decision_id"]}).json() == {"undone": True}
    assert api_client.get("/api/jobs/geo").json()["screened_out"] is True
    assert api_client.post("/api/jobs/geo/restore", json=body).json()["restored"] is True
    assert api_client.post("/api/jobs/geo/restore", json=body).json()["restored"] is True
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"geo", "uncertain"}
    snapshot = api_client.get("/api/jobs/geo").json()["restored_screening"]
    assert snapshot["version"] == body["version"] and snapshot["outcome"] == "excluded"
    assert snapshot["evidence"][0]["quote"] == "Must live in the US"
    next_version = "f" * 64
    conn.execute("UPDATE jobs SET current_version=%s WHERE id='geo'", (next_version,))
    conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,'geo','complete','{}',%s)",
                 (next_version, Jsonb({"outcome": "excluded", "reason": "Still excluded"})))
    assert api_client.get("/api/jobs/geo").json()["restored_screening"] == snapshot
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"geo", "uncertain"}
    assert api_client.post("/api/jobs/geo/restore", json=body).status_code == 409
    record_absences(conn, ["geo"])
    assert {r["id"] for r in api_client.get("/api/jobs/browse?queue=review&title=Restore+regression+role").json()["jobs"]} == {"uncertain"}


def test_restore_and_skip_save_the_location_quote_the_job_shows(conn, api_client, screened_jobs):
    # A location exclusion with no evidence list shows the screening's own quote, not the board's location text.
    screened_jobs("office", result={"outcome": "excluded", "location_scope": "excluded", "work_location": {
        "arrangement": "onsite", "places": ["Berlin"], "evidence": {"quote": "Work from our Berlin office"}}})
    body = {"version": version_for("office")}
    assert api_client.get("/api/jobs/office").json()["evidence"] == [
        {"quote": "Work from our Berlin office", "fact_ids": [], "source_url": None}]
    restored = api_client.post("/api/jobs/office/restore", json=body).json()
    assert api_client.get("/api/jobs/office").json()["restored_screening"]["evidence"][0]["quote"] == "Work from our Berlin office"
    api_client.post("/api/jobs/office/undo", json={**body, "decision_id": restored["decision_id"]})
    assert api_client.post("/api/jobs/office/skip", json=body).json()["skipped"] is True
    saved = conn.execute("SELECT evidence FROM decision_feedback WHERE job_id='office' AND action='skip'").fetchone()
    assert saved["evidence"]["screening_criterion"] == "location"
    assert saved["evidence"]["evidence"][0]["quote"] == "Work from our Berlin office"


def test_screen_out_reasons_reach_the_web_as_codes(api_client, screened_jobs):
    # The web words the reason in the reader's language, so each kind of screen-out names its code.
    screened_jobs("office", result={"outcome": "excluded", "location_scope": "excluded"})
    screened_jobs("unread", result={"outcome": "excluded", "location_scope": "unread"})
    # An older location exclusion with its own reason keeps it: the fallback code would word a different reason.
    screened_jobs("legacy", result={"outcome": "excluded", "location_scope": "excluded", "reason": "Outside the target work."})
    screened_jobs("duty", result={"outcome": "excluded", "screening_criterion": "avoid_required_duties",
                                  "preference_conflict": {"preference": "on-call rotations"}})
    rows = api_client.get("/api/jobs/browse?queue=screened_out&title=Restore+regression+role").json()["jobs"]
    assert {row["id"]: (row["screening_criterion"], row["avoided_duty"]) for row in rows} == {
        "geo": ("residence", None), "office": ("location", None), "unread": ("unplaced", None),
        "duty": ("avoid_required_duties", "on-call rotations"), "legacy": (None, None)}
