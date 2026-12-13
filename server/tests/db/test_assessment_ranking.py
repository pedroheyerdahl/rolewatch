from tests.search_fixtures import ingest_fixture, record_presence

import pytest
from psycopg.types.json import Jsonb

from rolewatch.store import profile_data, save_profile


@pytest.fixture
def ranked_jobs(conn):
    versions = [
        ("above-target", "strong", "target", "met", "eligible", "at_or_above_target"),
        ("above-minimum", "strong", "target", "met", "eligible", "at_or_above_minimum"),
        ("pay-unknown", "strong", "target", "met", "eligible", None),
        ("location-unknown", "strong", "target", "met", "unknown", None),
        ("requirements-gap", "strong", "target", "gaps", "eligible", None),
        ("role-unknown", "strong", None, "met", "eligible", None),
        ("legacy-plausible", "plausible", None, None, None, None),
    ]
    conn.execute("INSERT INTO sources(id,name,kind,url) VALUES ('rank-test','Rank test','custom','https://example.com')")
    for day, (job_id, outcome, role, requirements, location, pay) in enumerate(versions, start=1):
        posting = {"raw": {"publishedAt": f"2025-01-{day:02d}"}}
        result = {"outcome": outcome, **{key: value for key, value in (
            ("primary_work", role), ("requirements_fit", requirements), ("location_scope", location), ("pay_fit", pay)
        ) if value is not None}}
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
            VALUES (%s,%s,'Assessment ranking fixture','',%s,%s)""", (job_id, job_id, job_id, Jsonb(posting)))
        conn.execute("""INSERT INTO assessments(version,job_id,input,state,result)
            VALUES (%s,%s,'{}','complete',%s)""", (job_id, job_id, Jsonb(result)))
        conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES (%s,'rank-test')", (job_id,))


def test_recommended_uses_assessment_verdicts_before_paginating(api_client, ranked_jobs):
    params = {"queue": "review", "q": "Assessment ranking fixture", "limit": 2}
    first, second, third, final, empty = [
        api_client.get("/api/jobs/browse", params={**params, "offset": offset}).json()
        for offset in (0, 2, 4, 6, 8)
    ]
    assert first.keys() == {"jobs", "has_more", "inbox_revision"}
    assert api_client.get("/api/jobs/browse", params={**params, "separate_counts": True}).json() == first
    assert all(page["inbox_revision"] == first["inbox_revision"] for page in (second, third, final))
    assert [page["has_more"] for page in (first, second, third, final)] == [True, True, True, False]
    assert empty == {"jobs": [], "has_more": False, "inbox_revision": first["inbox_revision"]}
    metadata = api_client.get("/api/jobs/metadata", params={**params, "scope": "filtered"}).json()
    assert metadata["total"] == 7
    assert [job["id"] for page in (first, second, third, final) for job in page["jobs"]] == [
        "above-minimum", "above-target", "pay-unknown", "location-unknown", "requirements-gap", "role-unknown", "legacy-plausible",
    ]
    assert first["jobs"][0]["fit"] == {
        "role": "target", "requirements": "met", "location": "eligible", "pay": "at_or_above_minimum",
    }
    assert final["jobs"][-1]["fit"] == {
        "role": "unclear", "requirements": "unknown", "location": "unknown", "pay": "unknown",
    }
    assert api_client.get("/api/jobs/above-minimum").json()["fit"] == first["jobs"][0]["fit"]
    assert api_client.get("/api/jobs/above-target").json()["fit"]["pay"] == first["jobs"][1]["fit"]["pay"] == "preferred_currency"


def test_newest_keeps_posting_order_regardless_of_assessment(api_client, conn, ranked_jobs):
    conn.execute(
        "UPDATE jobs SET posting = %s WHERE id = 'legacy-plausible'",
        (Jsonb({"raw": {"first_published": "2025-01-07"}}),),
    )
    conn.execute(
        "UPDATE jobs SET posting = %s WHERE id = 'above-target'",
        (Jsonb({"raw": {"publishedAt": "invalid", "first_published": "2025-01-08"}}),),
    )
    response = api_client.get("/api/jobs/browse", params={
        "queue": "review", "q": "Assessment ranking fixture", "limit": 2, "sort": "newest",
    })
    assert [job["id"] for job in response.json()["jobs"]] == ["legacy-plausible", "role-unknown"]


def test_recommended_uses_current_target_level_for_saved_assessments(saves_queue_no_search, api_client, conn, ranked_jobs):
    level = {"level": "staff_principal", "quote": "Set engineering direction across teams."}
    conn.execute("UPDATE assessments SET result=result || %s WHERE job_id='above-target'",
                 (Jsonb({"role_level": level}),))
    conn.execute("""UPDATE assessments SET result=result || %s WHERE job_id='above-minimum'""",
                 (Jsonb({"role_level": {
                     "level": "mid", "quote": "Own assigned features.",
                 }}),))
    params = {"queue": "review", "q": "Assessment ranking fixture", "limit": 2}
    settings = {"residence": "BR", "skills": ["Build software"]}
    save_profile(conn, {**profile_data(conn), "criteria": settings})
    for targets, first_job, staff_matches in (
        (["staff_principal"], "above-target", True),
        (["mid"], "above-minimum", False),
        ([], "above-minimum", None),
    ):
        assert api_client.put("/api/criteria", json={**settings, "target_levels": targets}).status_code == 200
        jobs = api_client.get("/api/jobs/browse", params=params).json()["jobs"]
        assert {job["id"] for job in jobs} == {"above-target", "above-minimum"}
        assert jobs[0]["id"] == first_job
        assert api_client.get("/api/jobs/above-target").json()["role_level"] == (
            {**level, "matches_target": staff_matches} if staff_matches is not None else None
        )
    assert conn.execute("SELECT count(*) AS count FROM runs").fetchone()["count"] == 0


def test_grouped_live_ads_follow_the_sort_and_record_the_selected_application(api_client, conn, profile):
    from rolewatch.graph import BoilerplateBlock, review_content
    from rolewatch.store import enqueue_run
    from tests.search_fixtures import POSTING

    duties = ("Own the production pipelines that ingest varied source feeds and serve analytical models. "
              "Experience administering production databases, diagnosing failures, and communicating tradeoffs "
              "to technical stakeholders is required for every candidate.")
    generic = "A learning budget is available."
    posted_days = (3, 1, 2)
    posts = [
        {**POSTING, "key": f"review:{i}", "title": "Data Engineer", "company": "Review fixture",
         "url": f"https://jobs.ashbyhq.com/reviewfixture/post-{i}",
         "application_url": "https://jobs.ashbyhq.com/reviewfixture/post-1/application" if i == 1 else None,
         "description": duties if i != 1 else f"{duties}\n{generic}",
         "location": "Canada" if i == 2 else "Latin America",
         "raw": {"workplaceType": "Remote" if i else None, "publishedAt": f"2025-01-{posted_days[i]:02d}"}}
        for i in range(3)
    ]
    urls = {post["url"] for post in posts}
    run = enqueue_run(conn, "search")
    ids = [ingest_fixture(conn, post, profile, run, reposts=[(post, urls)])[0] for post in posts]
    record_presence(conn, "review-board", ids)
    outcomes = ("strong", "needs_review", "plausible")
    for i, job_id in enumerate(ids):
        result = {"outcome": outcomes[i], "location_scope": "eligible", "primary_work": "target",
                  "requirements_fit": "unknown" if i == 1 else "met",
                  "work_location": {"arrangement": "remote", "places": [posts[i]["location"]]}}
        if i == 1:
            result.update(review_content=review_content(posts[i]["description"], [BoilerplateBlock(first=generic, last=generic)]),
                          compared_posting=conn.execute("SELECT review_fingerprint FROM jobs WHERE id=%s", (job_id,)
                                                       ).fetchone()["review_fingerprint"])
        conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb(result), job_id))

    params = {"queue": "review", "limit": 1}
    first = api_client.get("/api/jobs/browse", params=params).json()
    page_two = api_client.get("/api/jobs/browse", params={**params, "offset": 1}).json()
    assert first["has_more"] and not page_two["has_more"]
    primary = first["jobs"][0]["id"]
    assert primary == ids[0]
    assert page_two["jobs"][0]["id"] == ids[2]
    detail = api_client.get(f"/api/jobs/{primary}").json()
    alternate, = detail["alternate_postings"]
    assert alternate["id"] == ids[1]
    newest = api_client.get("/api/jobs/browse", params={"queue": "review", "sort": "newest"}).json()
    assert [card["id"] for card in newest["jobs"]] == [ids[0], ids[2]]
    assert api_client.get("/api/jobs/metadata", params={**params, "scope": "filtered"}).json()["total"] == 2
    assert api_client.patch(f"/api/jobs/{alternate['id']}/application", json={"status": "Submitted"}).status_code == 200
    remaining = api_client.get("/api/jobs/browse", params=params).json()
    assert [card["id"] for card in remaining["jobs"]] == [ids[2]]
    assert conn.execute("SELECT status FROM jobs WHERE id=%s", (primary,)).fetchone()["status"] == "Not applied yet"
