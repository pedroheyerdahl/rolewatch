from tests.search_fixtures import ingest_fixture, record_presence

import pytest
from psycopg.types.json import Jsonb

from rolewatch.api_jobs import TITLE_CLOSENESS
from rolewatch.evals.targets.screening import title_closeness
from rolewatch.queues import AD_TEXT, INBOX_FILTER, REVIEW_JOBS, SCREENED_OUT_COUNT
from rolewatch.workspace_store import profile_data, save_profile


@pytest.fixture
def ranked_jobs(conn):
    versions = [
        ("above-target", "strong", "target", "met", "eligible", "at_or_above_target", 40),
        ("above-minimum", "strong", "target", "met", "eligible", "at_or_above_minimum", 90),
        ("pay-unknown", "strong", "target", "met", "eligible", None, 70),
        ("location-unknown", "strong", "target", "met", "unknown", None, 70),
        ("requirements-gap", "strong", "target", "gaps", "eligible", None, 20),
        ("role-unknown", "strong", None, "met", "eligible", None, None),
        ("legacy-plausible", "plausible", None, None, None, None, 95),
    ]
    for day, (job_id, outcome, role, requirements, location, pay, score) in enumerate(versions, start=1):
        result = {"outcome": outcome, **{key: value for key, value in (
            ("primary_work", role), ("requirements_fit", requirements), ("location_scope", location), ("pay_fit", pay),
            ("preference_score", score),
        ) if value is not None}}
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,posting_published,surfaced_at)
            VALUES (%s,%s,'Assessment ranking fixture','',%s,'{}',%s,now())""", (job_id, job_id, job_id, f"2025-01-{day:02d}"))
        conn.execute("""INSERT INTO assessments(version,job_id,input,state,result)
            VALUES (%s,%s,'{}','complete',%s)""", (job_id, job_id, Jsonb(result)))
        record_presence(conn, [job_id])


def test_recommended_orders_by_preference_score_before_paginating(api_client, ranked_jobs):
    params = {"queue": "review", "q": "Assessment ranking fixture", "limit": 2}
    first, second, third, final, empty = [
        api_client.get("/api/jobs/browse", params={**params, "offset": offset}).json()
        for offset in (0, 2, 4, 6, 8)
    ]
    assert first.keys() == {"jobs", "has_more", "inbox_revision"}
    assert all(page["inbox_revision"] == first["inbox_revision"] for page in (second, third, final))
    assert [page["has_more"] for page in (first, second, third, final)] == [True, True, True, False]
    assert empty == {"jobs": [], "has_more": False, "inbox_revision": first["inbox_revision"]}
    metadata = api_client.get("/api/jobs/metadata", params={**params, "scope": "filtered"}).json()
    assert metadata["total"] == 7
    # Screening's verdicts don't order the inbox. Equal scores go newest first, and an unscored job goes last.
    assert [job["id"] for page in (first, second, third, final) for job in page["jobs"]] == [
        "legacy-plausible", "above-minimum", "location-unknown", "pay-unknown", "above-target", "requirements-gap",
        "role-unknown",
    ]
    assert first["jobs"][0]["fit"] == {
        "role": "unclear", "requirements": "unknown", "location": "unknown", "pay": "unknown",
    }
    assert first["jobs"][1]["fit"] == {
        "role": "target", "requirements": "met", "location": "eligible", "pay": "at_or_above_minimum",
    }
    assert "preference_score" not in first["jobs"][0]
    assert api_client.get("/api/jobs/above-minimum").json()["fit"] == first["jobs"][1]["fit"]
    assert api_client.get("/api/jobs/above-target").json()["fit"]["pay"] == third["jobs"][0]["fit"]["pay"] == "preferred_currency"


def test_recommended_fuses_the_score_with_title_closeness(api_client, conn, ranked_jobs):
    titles = {"legacy-plausible": "Analytics Engineer", "above-minimum": "Staff Data Engineer",
              "role-unknown": "Senior Data Platform Engineer"}
    for job_id, title in titles.items():
        conn.execute("UPDATE jobs SET title=%s WHERE id=%s", (title, job_id))
    targets = ["Staff Data Engineer", "Data Platform Engineer"]
    save_profile(conn, {**profile_data(conn), "criteria": {"residence": "BR", "titles": targets}})
    closeness = conn.execute(f"SELECT j.title,{TITLE_CLOSENESS} AS closeness FROM jobs j").fetchall()
    assert {row["title"]: row["closeness"] for row in closeness} == {
        row["title"]: pytest.approx(title_closeness(row["title"], targets)) for row in closeness}

    jobs = api_client.get("/api/jobs/browse", params={"queue": "review", "q": "Assessment ranking fixture"}).json()["jobs"]
    # The exact title passes a higher score, and a job still waiting for its score is placed by its title.
    assert [job["id"] for job in jobs] == ["above-minimum", "legacy-plausible", "pay-unknown", "location-unknown",
                                           "role-unknown", "above-target", "requirements-gap"]


def test_newest_keeps_posting_order_regardless_of_assessment(api_client, conn, ranked_jobs):
    conn.execute("UPDATE jobs SET posting_published='2025-01-07' WHERE id='legacy-plausible'")
    conn.execute("UPDATE jobs SET posting_published='invalid' WHERE id='above-target'")
    response = api_client.get("/api/jobs/browse", params={
        "queue": "review", "q": "Assessment ranking fixture", "limit": 2, "sort": "newest",
    })
    assert [job["id"] for job in response.json()["jobs"]] == ["legacy-plausible", "role-unknown"]


def test_target_level_badge_follows_current_settings_for_saved_assessments(saves_queue_no_search, api_client, conn, ranked_jobs):
    level = {"level": "staff_principal", "quote": "Set engineering direction across teams."}
    conn.execute("UPDATE assessments SET result=result || %s WHERE job_id='above-target'",
                 (Jsonb({"role_level": level}),))
    conn.execute("""UPDATE jobs SET posting='{"index_board_version":"fixture"}' WHERE id='above-target'""")
    settings = {"residence": "BR", "skills": ["Build software"]}
    save_profile(conn, {**profile_data(conn), "criteria": settings})
    for targets, staff_matches in ((["staff_principal"], True), (["mid"], False), ([], None)):
        assert api_client.put("/api/criteria", json={**settings, "target_levels": targets}).status_code == 200
        assert api_client.get("/api/jobs/above-target").json()["role_level"] == (
            {**level, "matches_target": staff_matches} if staff_matches is not None else None
        )
    # The rank step reads target levels, so a change rescreens once.
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "rescreen"}]


def test_an_opening_listed_several_times_is_one_card_and_records_the_selected_application(api_client, conn, profile):
    from rolewatch.workspace_store import enqueue_run
    from tests.search_fixtures import POSTING

    duties = ("Own the production pipelines that ingest varied source feeds and serve analytical models. "
              "Experience administering production databases and diagnosing failures is required.")
    ads = [  # title, place, arrangement, location scope, score
        ("Data Engineer", "Mexico", "remote", "eligible", 60),
        ("Data Engineer", "Colombia", "remote", "unknown", 80),
        ("Staff Data Engineer", "Mexico", "remote", "eligible", 30),
        ("Data Engineer", "Blumenau", "hybrid", "eligible", 20),
        ("Data Engineer", "São Paulo", "hybrid", "eligible", 10),
    ]
    run, ids = enqueue_run(conn, "search"), []
    for i, (title, place, arrangement, scope, score) in enumerate(ads):
        post = {**POSTING, "key": f"review:{i}", "title": title, "company": "Review fixture", "location": place,
                "url": f"https://example.test/jobs/{i}", "application_url": None,
                # A repost can state a new posting date in the same text.
                "description": f"{duties} Posted On: {15 + i}-12-2026",
                "raw": {"publishedAt": f"2025-01-{9 - i:02d}"}}
        job_id = ingest_fixture(conn, post, profile, run)[0]
        ids.append(job_id)
        record_presence(conn, [job_id])
        conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb({
            "outcome": "plausible", "preference_score": score, "location_scope": scope, "primary_work": "target",
            "work_location": {"arrangement": arrangement, "places": [place]}}), job_id))
        conn.execute("UPDATE jobs SET surfaced_at=now() WHERE id=%s", (job_id,))
    conn.execute("RESET ROLE")
    conn.execute("UPDATE rolewatch_index.openings o SET role_key=lower(j.title), employer_key=j.employer_key FROM jobs j WHERE j.opening_id=o.id")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")

    def cards(**params):
        page = api_client.get("/api/jobs/browse", params={"queue": "review", **params}).json()
        return [card["id"] for card in page["jobs"]]

    # The copy that hires where the person lives stands for the job, ahead of one with a higher score.
    primary, copy, staff, blumenau, sao_paulo = ids
    assert cards() == cards(sort="newest") == [primary, staff, blumenau, sao_paulo]
    assert cards(limit=1, offset=1) == [staff]
    conn.execute("UPDATE rolewatch_control.workspaces SET previous_inbox_visit_at=now()-interval '1 hour'")
    conn.execute("""INSERT INTO covered_companies(key,name)
        SELECT employer_key,company FROM jobs WHERE id=%s""", (primary,))
    counted = api_client.get("/api/jobs/metadata", params={"queue": "review", "scope": "filtered"}).json()
    assert counted["total"] == api_client.get("/api/jobs/metadata", params={"scope": "queues"}).json()["totals"]["review"] == 4
    assert api_client.get("/api/matching").json()["new_since_visit"] == 4
    company, = api_client.get("/api/companies").json()["cover"]
    assert company["inbox_jobs"] == 4
    alternate, = api_client.get(f"/api/jobs/{primary}").json()["alternate_postings"]
    assert alternate["id"] == copy
    # Skipping the copy that may not hire there says nothing about the one that does. Applying settles both.
    assert api_client.patch(f"/api/jobs/{copy}/application", json={"status": "Decided not to apply"}).status_code == 200
    assert cards() == [primary, staff, blumenau, sao_paulo]
    assert api_client.patch(f"/api/jobs/{copy}/application", json={"status": "Submitted"}).status_code == 200
    assert cards() == [staff, blumenau, sao_paulo]
    assert conn.execute("SELECT status FROM jobs WHERE id=%s", (primary,)).fetchone()["status"] == "Not applied yet"


def test_the_inbox_looks_its_jobs_and_results_up_by_index(conn):
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,surfaced_at)
        SELECT 'planned-' || n,'Engineer','Example','','planned-' || n,'{}',CASE WHEN n<=20 THEN now() END
        FROM generate_series(1,2000) n""")
    conn.execute("""INSERT INTO assessments(version,job_id,input,state,result)
        SELECT id,id,'{}','complete','{"outcome":"strong"}' FROM jobs WHERE id LIKE 'planned-%'""")
    conn.execute("RESET ROLE")
    conn.execute("ANALYZE jobs, assessments")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")
    # Tables this small are cheaper to read whole, so leave PostgreSQL only the lookups a large one needs.
    for method in ("seqscan", "hashjoin", "mergejoin"):
        conn.execute(f"SET LOCAL enable_{method}=off")
    plan = "\n".join(row["QUERY PLAN"] for row in conn.execute(
        f"EXPLAIN SELECT a.result {REVIEW_JOBS} WHERE {INBOX_FILTER}"))
    assert "using jobs_seen on jobs j" in plan
    lookup = conn.execute(f"EXPLAIN SELECT j.id FROM jobs j WHERE {AD_TEXT}=%s", (b"text",)).fetchone()["QUERY PLAN"]
    assert "using jobs_ad_text on jobs j" in lookup
    # A join that row-level security can't trust becomes a filter over every result of the workspace.
    assert any("Index Cond" in line and "version = CASE" in line for line in plan.splitlines()), plan
    # The screened-out count reads results from its own index, without opening their rows.
    count = "\n".join(row["QUERY PLAN"] for row in conn.execute(f"EXPLAIN {SCREENED_OUT_COUNT}"))
    assert "Index Only Scan using assessments_excluding on assessments current_assessment" in count, count
