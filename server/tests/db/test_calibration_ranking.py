from psycopg.types.json import Jsonb

import pytest

pytestmark = pytest.mark.db


def test_history_orders_inbox_before_pagination(conn, api_client):
    for i in range(14):
        positive = i % 2 == 0
        decided = i < 12
        job_id = f"ranking-{i}"
        title = "Pipeline builder" if positive else "Sales specialist"
        status = ("Submitted" if positive else "Decided not to apply") if decided else "Not applied yet"
        posting = {"location": "Calibration fixture", "location_scope": "brazil"}
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
            VALUES (%s,%s,'Test','https://example.test',%s,%s,%s)""",
            (job_id, title, job_id, Jsonb(posting), status))
        if not decided:
            conn.execute("""INSERT INTO assessments(version,job_id,input,state,result)
                VALUES (%s,%s,'{}','complete','{"outcome":"plausible"}')""", (job_id, job_id))
            conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES (%s,'rank-test')", (job_id,))
    params = {"queue": "review", "place": "Calibration fixture", "limit": 1}
    def page(offset):
        response = api_client.get("/api/jobs/browse", params={**params, "offset": offset})
        assert response.status_code == 200, response.text
        return response.json()["jobs"][0]["title"]
    assert (page(0), page(1)) == ("Pipeline builder", "Sales specialist")
    conn.execute("""UPDATE jobs SET status=CASE status WHEN 'Submitted' THEN 'Decided not to apply'
                 ELSE 'Submitted' END WHERE id LIKE 'ranking-%%' AND status<>'Not applied yet'""")
    assert (page(0), page(1)) == ("Sales specialist", "Pipeline builder")
