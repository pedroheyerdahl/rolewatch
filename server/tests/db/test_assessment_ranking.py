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
    first, second, third, final = [
        api_client.get("/api/jobs/browse", params={**params, "offset": offset, "separate_counts": True}).json()
        for offset in (0, 2, 4, 6)
    ]
    assert first.keys() == {"jobs", "has_more"}
    assert [page["has_more"] for page in (first, second, third, final)] == [True, True, True, False]
    legacy = api_client.get("/api/jobs/browse", params=params).json()
    assert legacy == {"total": 7, "jobs": first["jobs"]}
    metadata = api_client.get("/api/jobs/metadata", params={**params, "scope": "filtered"}).json()
    assert metadata["total"] == 7
    assert [job["id"] for page in (first, second, third, final) for job in page["jobs"]] == [
        "above-target", "above-minimum", "pay-unknown", "location-unknown", "requirements-gap", "role-unknown", "legacy-plausible",
    ]
    assert first["jobs"][1]["fit"] == {
        "role": "target", "requirements": "met", "location": "eligible", "pay": "at_or_above_minimum",
    }
    assert final["jobs"][-1]["fit"] == {
        "role": "unclear", "requirements": "unknown", "location": "unknown", "pay": "unknown",
    }
    assert api_client.get("/api/jobs/above-minimum").json()["fit"] == first["jobs"][1]["fit"]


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


def test_recommended_uses_current_target_level_for_saved_assessments(api_client, conn, ranked_jobs):
    level = {"level": "staff_principal", "quote": "Set engineering direction across teams."}
    conn.execute("UPDATE assessments SET result=result || %s WHERE job_id='above-target'",
                 (Jsonb({"role_level": level}),))
    conn.execute("""UPDATE assessments SET result=result || %s WHERE job_id='above-minimum'""",
                 (Jsonb({"pay_fit": "at_or_above_target", "role_level": {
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
