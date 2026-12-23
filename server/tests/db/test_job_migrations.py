from psycopg.types.json import Jsonb

from rolewatch import migrations, store
from rolewatch.config import LOCAL_WORKSPACE_ID
from tests.index_fixtures import index_rows

OLD = {"key": "lever:acme:1", "title": "Engineer", "company": "Acme", "url": "https://jobs.lever.co/acme/1",
       "location": "Remote", "raw": {"categories": {}, "publisher": {"homepage": "https://acme.example"}}}


def test_the_upgrade_removes_retired_search_indexes(unmigrated_database, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(migrations, "MIGRATIONS", tuple(entry for entry in migrations.MIGRATIONS if entry[0] < 94))
        migrations.migrate()
    with store.db(control=True) as conn:
        conn.execute("""
            CREATE INDEX openings_role_places ON rolewatch_index.openings
                (employer_key, role_key, city_keys, country_keys, id) WHERE state<>'merged';
            CREATE INDEX embeddings_ann_2c3e65913803 ON rolewatch_index.embeddings
                USING hnsw ((embedding::halfvec(512)) halfvec_cosine_ops) WHERE model='text-embedding-3-small:512:2000';
            CREATE INDEX posting_versions_embedding_key ON rolewatch_index.posting_versions (embedding_key);
            CREATE INDEX openings_role ON rolewatch_index.openings
                (employer_key, role_key, id) WHERE state<>'merged'
        """)

    migrations.migrate()
    with store.db(control=True) as conn:
        indexes = conn.execute("""
            SELECT indexname FROM pg_indexes WHERE schemaname='rolewatch_index'
            AND indexname IN ('openings_role_places', 'embeddings_ann_2c3e65913803',
                              'posting_versions_embedding_key', 'openings_role')
        """).fetchall()
        assert indexes == [{"indexname": "openings_role"}]


def test_the_upgrade_keeps_decided_jobs_converts_listed_ones_and_deletes_the_rest(unmigrated_database, monkeypatch):
    done = [migration for _, migration in migrations.MIGRATIONS].index(migrations._retire_old_jobs)
    with monkeypatch.context() as before:
        before.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:done])
        migrations.migrate(provision_local=True)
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

    with monkeypatch.context() as after:
        after.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:done + 1])
        migrations.migrate(provision_local=True)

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


def test_the_upgrade_gives_each_job_one_opening(unmigrated_database, monkeypatch):
    done = [migration for _, migration in migrations.MIGRATIONS].index(migrations._one_job_per_opening)
    with monkeypatch.context() as before:
        before.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:done])
        migrations.migrate(provision_local=True)
    with store.db(control=True) as conn:
        source = conn.execute("""INSERT INTO rolewatch_index.sources(kind,url,employer,origin)
                                 VALUES ('lever','https://api.lever.co/v0/postings/acme','Acme','harvest') RETURNING id""").fetchone()["id"]
        openings = {row["title"]: row["id"] for row in conn.execute("""
            INSERT INTO rolewatch_index.openings(identity_keys,title,current_version,state) VALUES
                ('{}','kept','v','open'),('{}','closed','v','closed'),('{imported}','imported','v','closed'),
                ('{}','tracked','v','open'),('{}','merged','v','closed')
            RETURNING id,title""")}
        conn.execute("UPDATE rolewatch_index.openings SET state='merged',merged_into=%s WHERE title='merged'", (openings["kept"],))
        conn.execute("""INSERT INTO rolewatch_index.posting_presence(source_id,posting_key,opening_id,version,last_seen,present)
                        VALUES (%s,'lever:acme:split',%s,'v',now(),true),(%s,'lever:acme:tracked',%s,'v',now(),true)""",
                     (source, openings["closed"], source, openings["tracked"]))
    links = {"applied": ["kept"], "copy": ["merged"], "reopened": ["kept"], "split": ["merged", "closed"], "alone": ["closed"],
             "a stale copy": ["closed"]}
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        for job_id in (*links, "imported", "tracked", "unknown"):
            status = "Submitted" if job_id in ("applied", "imported", "tracked", "unknown") else "Not applied yet"
            posting = {**OLD, "key": f"lever:acme:{job_id}", "index_board_version": "old" if job_id == "a stale copy" else "v"}
            conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status,identity_keys)
                            VALUES (%s,'Engineer','Acme','https://jobs.lever.co/acme/1',%s,%s,%s,%s)""",
                         (job_id, job_id, Jsonb(posting), status, [job_id]))
            conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,%s,'complete','{}','{}')",
                         (job_id, job_id))
        for job_id, titles in links.items():
            conn.execute("INSERT INTO index_job_openings(job_id,opening_id,ranked) SELECT %s,id,%s FROM unnest(%s::bigint[]) id",
                         (job_id, job_id == "copy", [openings[title] for title in titles]))
        conn.execute("INSERT INTO application_events(job_id,status) VALUES ('reopened','Not applied yet')")

    migrations.migrate(provision_local=True)

    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        jobs = {row.pop("id"): row for row in conn.execute("SELECT id,opening_id,ranked,posting FROM jobs")}
        # `copy` was never acted on, so it goes, and what it ranked for stays with the application. `split` is still open
        # under the opening its first posting merged into, so it is one more copy.
        # `a stale copy` was judged on a posting the opening no longer shows.
        assert {job_id: (job["opening_id"], job["ranked"]) for job_id, job in jobs.items()} == {
            "applied": (openings["kept"], True), "reopened": (None, False), "alone": (openings["closed"], False),
            "imported": (openings["imported"], False), "tracked": (openings["tracked"], False), "unknown": (None, False)}
        assert {row["job_id"] for row in conn.execute("SELECT job_id FROM assessments")} == jobs.keys()
        assert jobs["applied"]["posting"]["raw"] == OLD["raw"]
        assert jobs["alone"]["posting"] == {"key": "lever:acme:alone", "location": "Remote", "index_board_version": "v"}
