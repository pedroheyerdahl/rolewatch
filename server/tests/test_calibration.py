from contextlib import nullcontext
import os

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from rolewatch import api
from rolewatch.calibration import employer_fold, fit, pair_credit, score, validate
from rolewatch.store import db, initialize


def test_history_weights_and_employer_holdout():
    rows = [{"company": f"Firm {i}", "title": title, "label": label}
            for i in range(20) for title, label in
            (("Data Engineer", "consider"), ("Sales Engineer", "skip"))]
    weights = fit(rows)
    assert score("Data Engineer", weights) > score("Sales Engineer", weights)
    assert score("unseen", weights) == 0
    assert not fit(rows[:4])
    assert employer_fold("Firm, Inc.") == employer_fold("FIRM INC")
    assert pair_credit([1, 2], [1, 3]) == (1.5, 4)
    assert validate(rows)["pairwise_accuracy"] == 1
    assert validate([{**r, "company": "One employer"} for r in rows])["pairwise_accuracy"] == .5


@pytest.mark.skipif(not os.getenv("ROLEWATCH_TEST_DB_URL"), reason="requires disposable Postgres")
def test_history_orders_inbox_before_pagination(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    with db() as conn:
        monkeypatch.setattr(api, "db", lambda: nullcontext(conn))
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
                result = {"outcome": "plausible", "work_location": {"arrangement": "remote", "places": ["Calibration fixture"]}}
                conn.execute("""INSERT INTO assessments(version,job_id,input,state,result)
                    VALUES (%s,%s,'{}','complete',%s)""", (job_id, job_id, Jsonb(result)))
                conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES (%s,'rank-test')", (job_id,))
        client = TestClient(api.app)
        params = {"queue": "review", "place": "Remote · Calibration fixture", "limit": 1}
        def page(offset):
            response = client.get("/api/jobs/browse", params={**params, "offset": offset})
            assert response.status_code == 200, response.text
            return response.json()["jobs"][0]["title"]
        assert (page(0), page(1)) == ("Pipeline builder", "Sales specialist")
        conn.execute("""UPDATE jobs SET status=CASE status WHEN 'Submitted' THEN 'Decided not to apply'
                     ELSE 'Submitted' END WHERE id LIKE 'ranking-%%' AND status<>'Not applied yet'""")
        assert (page(0), page(1)) == ("Sales specialist", "Pipeline builder")
        conn.rollback()
