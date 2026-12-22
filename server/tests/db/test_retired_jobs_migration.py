from psycopg.types.json import Jsonb

from rolewatch import store
from rolewatch.config import LOCAL_WORKSPACE_ID
from tests.index_fixtures import index_rows

OLD = {"key": "lever:acme:1", "title": "Engineer", "company": "Acme", "url": "https://jobs.lever.co/acme/1",
       "location": "Remote", "raw": {"categories": {}, "publisher": {"homepage": "https://acme.example"}}}


def test_the_upgrade_keeps_decided_jobs_converts_listed_ones_and_deletes_the_rest(unmigrated_database, monkeypatch):
    done = [migration for _, migration in store.MIGRATIONS].index(store._retire_old_jobs)
    with monkeypatch.context() as before:
        before.setattr(store, "MIGRATIONS", store.MIGRATIONS[:done])
        store.migrate(provision_local=True)
    with store.db(control=True) as conn:
        source = conn.execute("""INSERT INTO rolewatch_index.sources(kind,url,employer,origin) VALUES
            ('greenhouse','https://boards-api.greenhouse.io/v1/boards/acme/jobs','Acme','workspace') RETURNING id""").fetchone()["id"]
        opening = conn.execute("""INSERT INTO rolewatch_index.openings(identity_keys,title,current_version)
                                  VALUES ('{}','Engineer','newest') RETURNING id""").fetchone()["id"]
        conn.execute("""INSERT INTO rolewatch_index.posting_presence(source_id,posting_key,opening_id,version,last_seen,present)
                        VALUES (%s,'lever:acme:1',%s,'own',now(),true)""", (source, opening))
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("""INSERT INTO sources(id,name,kind,url,watched) VALUES
            ('watched','Acme','greenhouse','https://boards-api.greenhouse.io/v1/boards/ACME/jobs',true),
            ('left','Globex','greenhouse','https://boards-api.greenhouse.io/v1/boards/globex/jobs',false)""")
        for job_id, status, posting in (
                ("listed", "Not applied yet", OLD), ("merged", "Not applied yet", {**OLD, "key": "lever:acme:2"}),
                ("applied", "Submitted", OLD), ("skipped", "Decided not to apply", OLD),
                ("reopened", "Not applied yet", OLD), ("untouched", "Not applied yet", OLD),
                ("current", "Not applied yet", {**OLD, "index_board_version": "now"})):
            conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
                            VALUES (%s,'Engineer','Acme','https://jobs.lever.co/acme/1',%s,%s,%s)""",
                         (job_id, job_id, Jsonb(posting), status))
            conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,%s,'complete',%s,'{}')",
                         (job_id, job_id, Jsonb({"posting": {"key": posting["key"], "board_facts": {}}})))
            conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES (%s,'left')", (job_id,))
        conn.execute("UPDATE jobs SET duplicate_of='untouched' WHERE id='skipped'")
        conn.execute("INSERT INTO application_events(job_id,status) VALUES ('reopened','Not applied yet')")
        conn.execute("INSERT INTO index_job_openings(job_id,opening_id) SELECT id,%s FROM unnest(ARRAY['listed','merged']) id",
                     (opening,))
        kept = "SELECT * FROM jobs WHERE id IN ('applied','reopened','current') ORDER BY id"
        inputs = "SELECT version,job_id,state,input,result FROM assessments WHERE job_id IN ('applied','skipped','reopened','current') ORDER BY job_id"
        frozen = conn.execute(kept).fetchall(), conn.execute(inputs).fetchall()

    store.migrate(provision_local=True)

    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        assert (conn.execute(kept).fetchall(), conn.execute(inputs).fetchall()) == frozen
        jobs = {row["id"]: row for row in conn.execute("SELECT id,posting,duplicate_of FROM jobs")}
        assert jobs.keys() == {"listed", "merged", "applied", "skipped", "reopened", "current"}
        assert jobs["skipped"]["duplicate_of"] is None
        # A listed job names the version its own board shows, or the one its opening shows when no board lists its key.
        publisher = {"raw": {"publisher": OLD["raw"]["publisher"]}}
        assert jobs["listed"]["posting"] == {**OLD, **publisher, "index_board_version": "own"}
        assert jobs["merged"]["posting"]["index_board_version"] == "newest"
        assert conn.execute("SELECT input->'posting' AS posting FROM assessments WHERE job_id='listed'").fetchone() == {
            "posting": {"key": OLD["key"], "index_board_version": "own"}}
        assert conn.execute("SELECT key,name,source_id FROM covered_companies").fetchall() == [
            {"key": "acme", "name": "Acme", "source_id": source}]
    assert index_rows("SELECT to_regclass('public.sources') AS boards,to_regclass('public.job_sources') AS links") == [
        {"boards": None, "links": None}]
