import zstandard
from psycopg.types.json import Jsonb

from rolewatch import index_store, index_text, index_version, migrations, store
from rolewatch.config import LOCAL_WORKSPACE_ID
from tests.index_fixtures import index_rows

OLD = {"key": "lever:acme:1", "title": "Engineer", "company": "Acme", "url": "https://jobs.lever.co/acme/1",
       "location": "Remote", "raw": {"categories": {}, "publisher": {"homepage": "https://acme.example"}}}


def test_the_upgrade_removes_retired_search_indexes(unmigrated_database, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(migrations, "MIGRATIONS", tuple(entry for entry in migrations.MIGRATIONS if entry[0] < 98))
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
                ('{}','kept','aa','open'),('{}','closed','aa','closed'),('{imported}','imported','aa','closed'),
                ('{}','tracked','aa','open'),('{}','merged','aa','closed')
            RETURNING id,title""")}
        conn.execute("UPDATE rolewatch_index.openings SET state='merged',merged_into=%s WHERE title='merged'", (openings["kept"],))
        conn.execute("""INSERT INTO rolewatch_index.posting_presence(source_id,posting_key,opening_id,version,last_seen,present)
                        VALUES (%s,'lever:acme:split',%s,'aa',now(),true),(%s,'lever:acme:tracked',%s,'aa',now(),true)""",
                     (source, openings["closed"], source, openings["tracked"]))
    links = {"applied": ["kept"], "copy": ["merged"], "reopened": ["kept"], "split": ["merged", "closed"], "alone": ["closed"],
             "a stale copy": ["closed"]}
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        for job_id in (*links, "imported", "tracked", "unknown"):
            status = "Submitted" if job_id in ("applied", "imported", "tracked", "unknown") else "Not applied yet"
            posting = {**OLD, "key": f"lever:acme:{job_id}", "index_board_version": "bb" if job_id == "a stale copy" else "aa"}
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
        assert jobs["alone"]["posting"] == {"key": "lever:acme:alone", "location": "Remote", "index_board_version": "aa"}


def test_the_reshape_keeps_every_version_and_what_names_it(unmigrated_database, monkeypatch):
    done = [migration for _, migration in migrations.MIGRATIONS].index(migrations._packed_versions)
    with monkeypatch.context() as before:
        before.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:done])
        migrations.migrate()
    monkeypatch.setattr(migrations, "VERSIONS_PER_COPY", 2)
    # `unread` was saved without board facts, and retention cut `cut` down to an excerpt.
    first, second, unread, cut, gone = (name * 32 for name in ("a1", "a2", "a3", "a4", "0f"))
    postings = {digest: {"key": f"greenhouse:acme:{digest[:2]}", "title": "Engineer", "company": "Acmé",
                         "raw": {"location": {"name": "Remote - Brazil"}}} for digest in (first, second, unread, cut)}
    facts = {"employer": {"claims": [{"value": "Acmé", "source": "board_field", "ref": "company", "quote": "Acmé"}]}}
    with store.db(control=True) as conn:
        source = conn.execute("""INSERT INTO rolewatch_index.sources(kind,url,employer,origin) VALUES
            ('greenhouse','https://boards-api.greenhouse.io/v1/boards/acme/jobs','Acme','workspace') RETURNING id""").fetchone()["id"]
        text = index_text.digest("Build pipelines.")
        conn.execute("INSERT INTO rolewatch_index.texts (digest,body) VALUES (%s,%s)",
                     (text, zstandard.ZstdCompressor().compress(b"Build pipelines.")))
        openings = [conn.execute("""INSERT INTO rolewatch_index.openings(identity_keys,title,current_version,signed_version)
                                    VALUES ('{}','Engineer',%s,%s) RETURNING id""", versions).fetchone()["id"]
                    for versions in ((second, first), (unread, None), (gone, gone))]
        for opening, digest in ((openings[0], first), (openings[0], second), (openings[1], unread), (openings[1], cut)):
            conn.execute("""INSERT INTO rolewatch_index.posting_versions
                                (opening_id,version,posting,source_id,embedding_key,read_digest,description_digest)
                            VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                         (opening, digest, Jsonb(postings[digest] | ({"trimmed": "excerpt"} if digest == cut else {})), source,
                          "e" * 64, "d" * 64, text))
        for digest in (first, second):
            conn.execute("""INSERT INTO rolewatch_index.version_board_facts (opening_id,version,facts,location_digest)
                            VALUES (%s,%s,%s,%s)""", (openings[0], digest, Jsonb(facts), "c" * 64))
        for opening, digest in zip(openings, (first, unread, gone), strict=True):
            conn.execute("""INSERT INTO rolewatch_index.posting_presence(source_id,posting_key,opening_id,version,last_seen,present)
                            VALUES (%s,%s,%s,%s,now(),true)""", (source, digest, opening, digest))
            conn.execute("INSERT INTO rolewatch_index.read_demand(opening_id,version) VALUES (%s,%s)", (opening, digest))
        # Someone set the second read aside under a name that is no digest.
        for step in ("b" * 64, "b" * 64 + "-aside"):
            conn.execute("INSERT INTO rolewatch_index.saved_facts(step_digest,read_digest,facts) VALUES (%s,%s,'{}')",
                         (step, "d" * 64))

    migrations.migrate()

    versions = {row["version"]: row for row in index_rows("""
        SELECT id,opening_id,encode(version,'hex') AS version,posting,facts AS board_facts,trimmed,description_digest,
               encode(location_digest,'hex') AS location_digest,encode(read_digest,'hex') AS read_digest
        FROM rolewatch_index.posting_versions""")}
    assert {digest: row["posting"] for digest, row in versions.items()} == postings
    assert {digest: row["trimmed"] for digest, row in versions.items()} == {
        first: None, second: None, unread: None, cut: "excerpt"}
    assert all(row["description_digest"] == text and row["read_digest"] == "d" * 64 for row in versions.values())
    assert versions[first]["board_facts"] == versions[second]["board_facts"] == facts
    # The reader fills in the facts no version had, and code checks that location again.
    read = index_version.read_board_facts("greenhouse", postings[unread])
    assert versions[unread]["board_facts"] == versions[cut]["board_facts"] == read
    assert versions[unread]["location_digest"] == index_store.location_digest(
        postings[unread] | {"description": "Build pipelines."}, read)
    assert (versions[first]["location_digest"], versions[cut]["location_digest"]) == ("c" * 64, None)
    assert {row["opening_id"] for row in index_rows("SELECT opening_id FROM rolewatch_index.opening_work WHERE job='locations'")
            } >= {openings[1]}
    ids = {digest: row["id"] for digest, row in versions.items()}
    assert [(row["current_version_id"], row["signed_version_id"]) for row in index_rows(
        "SELECT current_version_id,signed_version_id FROM rolewatch_index.openings ORDER BY id")] == [
        (ids[second], ids[first]), (ids[unread], None), (0, None)]
    assert [row["version_id"] for row in index_rows(
        "SELECT version_id FROM rolewatch_index.posting_presence ORDER BY opening_id")] == [ids[first], ids[unread], 0]
    assert [row["version_id"] for row in index_rows(
        "SELECT version_id FROM rolewatch_index.read_demand ORDER BY opening_id")] == [ids[first], ids[unread]]
    assert len(index_rows("SELECT FROM rolewatch_index.saved_facts WHERE read_digest=%s", bytes.fromhex("d" * 64))) == 2
    # New versions are numbered after the copied ones.
    assert index_rows("SELECT nextval('rolewatch_index.posting_versions_id_seq') AS id")[0]["id"] > max(ids.values())


def test_the_upgrade_marks_texts_that_differ_only_in_their_posting_date(unmigrated_database, monkeypatch):
    done = [migration for _, migration in migrations.MIGRATIONS].index(migrations._undated_texts)
    with monkeypatch.context() as before:
        before.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:done])
        migrations.migrate(provision_local=True)
    texts = {"first": "Build pipelines.\nPosted On:\n15-12-2026\nApply.", "repost": "Build pipelines.\nPosted On:\n23-12-2026\nApply.",
             "cohort": "Build pipelines.\nStarts 23-12-2026\nApply."}
    with store.db(control=True) as conn:
        index_text.save(conn, texts.values())
        conn.execute("""INSERT INTO rolewatch_index.openings(identity_keys,title,role_key,signed_version_id,current_version_id)
                        VALUES ('{}','Engineer job','engineer job',0,0),('{}','Engineer','engineer',0,0)""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        for job_id, text in texts.items():
            conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,description_digest)
                            VALUES (%s,'Engineer','Acme','https://jobs.lever.co/acme/1',%s,'{}',%s)""",
                         (job_id, job_id, index_text.digest(text)))

    migrations.migrate(provision_local=True)

    with store.db(control=True) as conn:
        undated = {row["id"]: row["undated_digest"] for row in conn.execute("SELECT id,undated_digest FROM jobs")}
        assert undated["first"] == undated["repost"] is not None and undated["cohort"] is None
        assert [row["title"] for row in conn.execute(
            "SELECT title FROM rolewatch_index.openings WHERE signed_version_id IS NULL")] == ["Engineer job"]
