from psycopg.types.json import Jsonb

from rolewatch import store
from tests.search_fixtures import POSTING


def test_profile_migration_preserves_old_inputs_and_can_be_retried(disposable_database):
    from rolewatch.migrate import migrate

    store.initialize()
    job_id = store.posting_id(POSTING)
    original = {"posting": POSTING, "profile": {"criteria": {"salary_reference": 144000}}, "mode": "manual"}
    legacy_float = {**original, "profile": {"criteria": {"salary_reference": 144000.0}}}
    with store.db() as conn:
        conn.execute("DROP VIEW assessment_inputs")
        conn.execute("ALTER TABLE assessments DROP CONSTRAINT assessment_input_without_profile, DROP COLUMN profile_snapshot_id")
        conn.execute("DROP TABLE assessment_profiles")
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                        VALUES (%s,'Engineer','Employer','https://example.test','v1',%s)""",
                     (job_id, Jsonb(POSTING)))
        conn.execute("""INSERT INTO assessments(version,job_id,state,input,review)
                        VALUES ('v1',%s,'review',%s,'{"decision":"accept"}'),
                               ('v0',%s,'complete','{}',NULL), ('v2',%s,'complete',%s,NULL)""",
                     (job_id, Jsonb(original), job_id, job_id, Jsonb(legacy_float)))
        database = conn.info.dbname

    assert migrate("001-assessment-profiles", database) == 2
    assert migrate("001-assessment-profiles", database) == 0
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
