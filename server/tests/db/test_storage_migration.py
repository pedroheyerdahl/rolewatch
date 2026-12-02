import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from rolewatch import api, store, worker
from tests.search_fixtures import POSTING


def test_profile_migration_preserves_old_inputs_and_can_be_retried(disposable_database):
    from rolewatch.migrate import migrate

    store.initialize()
    job_id = store.posting_id(POSTING)
    original = {"posting": POSTING, "profile": {"criteria": {"salary_reference": 144000}}, "mode": "manual"}
    legacy_float = {**original, "profile": {"criteria": {"salary_reference": 144000.0}}}
    with store.db() as conn:
        conn.execute("DROP VIEW assessment_inputs")
        conn.execute("""ALTER TABLE assessments DROP CONSTRAINT assessment_input_without_profile,
                        DROP COLUMN profile_snapshot_id, DROP COLUMN baseline_ats_input""")
        conn.execute("DROP TABLE assessment_profiles")
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                        VALUES (%s,'Engineer','Employer','https://example.test','v1',%s)""",
                     (job_id, Jsonb(POSTING)))
        conn.execute("""INSERT INTO assessments(version,job_id,state,input,review)
                        VALUES ('v1',%s,'review',%s,'{"decision":"accept"}'),
                               ('v0',%s,'complete','{}',NULL), ('v2',%s,'complete',%s,NULL)""",
                     (job_id, Jsonb(original), job_id, job_id, Jsonb(legacy_float)))
        database = conn.info.dbname

    with pytest.raises(RuntimeError, match="migrate-storage"), TestClient(api.app):
        pass
    with pytest.raises(RuntimeError, match="migrate-storage"):
        worker.prepare_workspace(None)

    assert migrate(database) == 1
    assert migrate(database) == 0
    with TestClient(api.app) as client:
        assert client.get("/api/health").status_code == 200
    with store.db() as conn:
        assert conn.execute("SELECT version,input FROM assessment_inputs ORDER BY version").fetchall() == [
            {"version": "v0", "input": {}}, {"version": "v1", "input": original},
            {"version": "v2", "input": legacy_float},
        ]
        assert conn.execute("""SELECT input->'profile'->'criteria'->>'salary_reference' AS salary
                               FROM assessment_inputs WHERE version='v2'""").fetchone()["salary"] == "144000.0"
        assert conn.execute("SELECT state,review FROM assessments WHERE version='v1'").fetchone() == {
            "state": "review", "review": {"decision": "accept"},
        }


def test_posting_migration_keeps_frozen_ats_inputs_for_existing_baseline_only(disposable_database, profile):
    from rolewatch import baseline
    from rolewatch.migrate import migrate

    store.initialize()
    raw = {"id": "exact", "title": "Engineer", "jobUrl": POSTING["url"],
           "descriptionPlain": POSTING["description"], "workplaceType": "Remote",
           "compensation": {"compensationTiers": [{"components": [
               {"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD", "maxValue": 190000},
           ]}]}}
    with store.db() as conn:
        run = store.enqueue_run(conn, "live")
        ids = []
        for suffix in ("labeled", "unlabeled", "external"):
            posting = {**POSTING, "key": f"ashby:storage:{suffix}", "raw": {**raw, "id": suffix}}
            if suffix == "external":
                posting["url"] = "https://example.test/external"
            assert store.version_posting(conn, posting, profile, "manual", run)
            job_id = store.posting_id(posting)
            ids.append(job_id)
            conn.execute("""UPDATE jobs SET posting=posting || %s WHERE id=%s""",
                         (Jsonb({"raw": posting["raw"], "description": "An older normalized description."}), job_id))
        conn.execute("UPDATE assessments SET state='complete',result='{\"outcome\":\"strong\"}'")
        for job_id in (ids[0], ids[2]):
            store.record_status(conn, job_id, "Submitted")
        conn.execute("ALTER TABLE assessments DROP CONSTRAINT assessment_input_without_profile")
        database = conn.info.dbname

    assert migrate(database) == 1
    with store.db() as conn:
        assert conn.execute("""SELECT DISTINCT posting->>'description' AS description,
                                      posting->'raw' ? 'descriptionPlain' AS has_raw_description,
                                      (posting->>'salary_usd_max')::int AS salary_usd_max
                               FROM jobs""").fetchall() == [
            {"description": POSTING["description"], "has_raw_description": False, "salary_usd_max": 190000},
        ]
        assert conn.execute("SELECT count(baseline_ats_input) AS n FROM assessments").fetchone()["n"] == 1
        store.record_status(conn, ids[1], "Submitted")

    assert migrate(database) == 0
    with store.db() as conn:
        replays = [row["input"] for row in baseline.history_replay_rows(conn)]
    assert len(replays) == 3
    assert [envelope["baseline_raw"] for envelope in replays if "baseline_raw" in envelope] == [{**raw, "id": "labeled"}]
    assert {envelope["posting"]["description"] for envelope in replays} == {POSTING["description"]}
