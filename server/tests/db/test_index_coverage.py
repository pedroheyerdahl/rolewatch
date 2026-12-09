import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from rolewatch import index_crawl, index_dedup, index_store, job_search_apis, paid_usage, source_http, store
from rolewatch.config import INDEX_WORKSPACE_ID
from rolewatch.evals import __main__ as evals
from rolewatch.evals.targets import index_coverage

BOARD = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
JOBS = "https://job-boards.greenhouse.io/acme/jobs"
PUBLISHED = datetime.now(UTC).replace(microsecond=0) - timedelta(days=3)


def listing(number):
    return {"id": number, "title": f"Engineer {number}", "first_published": PUBLISHED.isoformat(),
            "absolute_url": f"{JOBS}/{number}", "content": "Build data pipelines.", "location": {"name": "Remote"}}


@pytest.fixture(autouse=True)
def disable_embeddings(monkeypatch):
    monkeypatch.setattr(index_crawl, "model_configured", lambda: False)


def ref(sample, url, title, employer="Acme", family=None):
    return index_coverage.reference(sample, url, employer, title, "Remote", country="GB", family=family)


def write_sample(directory, sample, references):
    (directory / sample).mkdir(parents=True)
    (directory / sample / "cases.json").write_text(json.dumps({"sample": sample, "references": references}))


def test_coverage_reports_recall_freshness_spend_and_capture_recapture(disposable_database, monkeypatch, tmp_path):
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [listing(1), listing(2), listing(5)]})
    monkeypatch.setattr(index_coverage, "MISSES_ROOT", tmp_path / "misses")
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
    now = datetime.now(UTC)
    index_crawl.crawl_tick(uuid4(), now=now)
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.sources SET created_at=%s", (PUBLISHED - timedelta(days=1),))
        for title, hours in (("Engineer 1", 2), ("Engineer 2", 10), ("Engineer 5", 4)):
            conn.execute("UPDATE rolewatch_index.openings SET first_seen=%s WHERE title=%s",
                         (PUBLISHED + timedelta(hours=hours), title))
        conn.execute("""INSERT INTO rolewatch_control.provider_usage (workspace_id,day,provider,calls,estimated_dollars)
                        VALUES (%s,%s,'openai',3,0.5)""", (INDEX_WORKSPACE_ID, index_store.due_slot(now).date()))
    # The licensed and audit samples share Engineer 1 and the missing Engineer 3.
    write_sample(tmp_path / "samples", "licensed", [
        ref("licensed", f"{JOBS}/1", "Engineer 1"),
        ref("licensed", "https://acme.example/careers/engineer-2", "engineer 2", employer="ACME"),
        ref("licensed", f"{JOBS}/3", "Engineer 3"),
        ref("licensed", "https://globex.example/jobs/4", "Analyst", employer="Globex"),
    ])
    write_sample(tmp_path / "samples", "audit", [
        ref("audit", f"{JOBS}/1", "Engineer 1", family="software engineer"),
        ref("audit", f"{JOBS}/3", "Engineer 3", family="software engineer"),
        ref("audit", f"{JOBS}/5", "Engineer 5", family="software engineer"),
    ])

    assert evals.main(["index_coverage", "--dataset", str(tmp_path / "samples"), "--out", str(tmp_path / "r.json")]) == 0

    quality = json.loads((tmp_path / "r.json").read_text())["quality"]
    assert quality["recall"] == {"found": 4, "references": 7, "recall": 4 / 7}
    assert {sample: cell["found"] for sample, cell in quality["recall_by"]["sample"].items()} == {"audit": 2, "licensed": 2}
    assert quality["recall_by"]["source_kind"]["web"] == {"found": 1, "references": 2, "recall": 0.5}
    assert quality["capture_recapture"] == [{
        "country": "GB", "family": None, "samples": ["audit", "licensed"], "first": 3, "second": 4,
        "overlap": 2, "estimated_total": 6.0, "index_share": 0.6,
    }]
    assert quality["freshness"] == {"greenhouse": {"openings": 3, "median_hours": 4.0, "p90_hours": 10.0}}
    assert quality["spend"] == [{"slot": index_store.due_slot(now).isoformat(), "source_reads": 1, "provider_usd": 0.5}]
    misses = sorted(path.relative_to(tmp_path / "misses").parts[0] for path in (tmp_path / "misses").rglob("*.json"))
    assert misses == ["audit", "licensed", "licensed"]


def test_a_user_find_counts_only_if_the_index_held_it_open_within_a_day_of_the_find(disposable_database, monkeypatch):
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [listing(1)]})
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
    index_crawl.crawl_tick(uuid4(), now=datetime.now(UTC))
    with store.db(control=True) as conn:
        first_seen = conn.execute("SELECT first_seen FROM rolewatch_index.openings").fetchone()["first_seen"]

        def lookup(found_at):
            find = index_coverage.reference("user_finds", f"{JOBS}/1", "Acme", "Engineer 1", found_at=found_at)
            return index_coverage.lookup(conn, find)

        assert lookup(first_seen - timedelta(hours=20))["found"]
        assert lookup(first_seen - timedelta(hours=30)) == {"found": False, "reason": "not_open_when_found"}
        conn.execute("UPDATE rolewatch_index.openings SET state='closed', closed_at=%s", (first_seen + timedelta(hours=1),))
        assert lookup(first_seen + timedelta(hours=2)) == {"found": False, "reason": "not_open_when_found"}

    # The employer reposts the job under a new requisition that dedup has not merged. The find counts against the repost.
    monkeypatch.setattr(index_dedup, "DEDUP_MERGES", False)
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [{**listing(2), "title": "Engineer 1"}]})
    index_crawl.crawl_tick(uuid4(), now=datetime.now(UTC) + timedelta(hours=12))
    with store.db(control=True) as conn:
        assert lookup(first_seen + timedelta(hours=2)) == {"found": True, "matched_by": "employer_title",
                                                           "index_state": "open"}


def test_worker_scores_user_finds_after_each_crawl(disposable_database, monkeypatch):
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [listing(1)]})
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
    index_crawl.crawl_tick(uuid4(), now=datetime.now(UTC))
    with store.db(control=True) as conn:
        card, = conn.execute("SELECT sample,crawl_run_id,scorecard FROM rolewatch_index.coverage_scorecards").fetchall()
    # With no audit engine keyed and capped, the audit sample is skipped.
    assert card["sample"] == "user_finds" and card["crawl_run_id"] is not None
    assert card["scorecard"]["recall"] == {"found": 0, "references": 0, "recall": None}


def test_worker_runs_the_audit_once_per_interval(disposable_database, monkeypatch):
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [listing(1)]})
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    monkeypatch.setenv("ROLEWATCH_SERPAPI_DAILY_CALL_LIMIT", "10")
    monkeypatch.setattr(index_coverage, "AUDIT_COUNTRIES", ("GB",))
    monkeypatch.setattr(index_coverage, "AUDIT_FAMILIES", ("software engineer",))
    searches = []

    def read_response(request, **_):
        searches.append(request.full_url)
        return json.dumps({"jobs_results": [{"title": "Engineer 1", "company_name": "Acme", "location": "Remote",
                                             "apply_options": [{"link": f"{JOBS}/1"}]}]})

    monkeypatch.setattr(job_search_apis, "read_response", read_response)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
    now = datetime.now(UTC)
    index_crawl.crawl_tick(uuid4(), now=now)
    index_crawl.crawl_tick(uuid4(), now=now + timedelta(hours=12))
    with store.db(control=True) as conn:
        cards = conn.execute("""SELECT sample,scorecard FROM rolewatch_index.coverage_scorecards
                                WHERE sample='audit'""").fetchall()
    assert len(searches) == 1
    card, = cards
    assert card["scorecard"]["recall"] == {"found": 1, "references": 1, "recall": 1.0}
    assert card["scorecard"]["references_by_country"] == {"GB": 1}


def test_index_workspace_audit_spend_is_outside_the_per_user_lifetime_budget(disposable_database):
    with store.bind_workspace(INDEX_WORKSPACE_ID):
        call = paid_usage.reserve_call("serpapi", paid_usage.LIFETIME_PROVIDER_BUDGET + 1)
        paid_usage.record_usage(call, estimated_dollars=paid_usage.LIFETIME_PROVIDER_BUDGET + 1)
        paid_usage.reserve_call("serpapi", paid_usage.LIFETIME_PROVIDER_BUDGET)


def test_a_daily_limit_stops_only_its_engine_and_saves_the_audit_as_incomplete(disposable_database, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    monkeypatch.setenv("ADZUNA_APP_ID", "test-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "test-key")
    monkeypatch.setenv("ROLEWATCH_ADZUNA_DAILY_CALL_LIMIT", "10")
    monkeypatch.setenv("ROLEWATCH_SERPAPI_DAILY_CALL_LIMIT", "1")
    monkeypatch.setattr(index_coverage, "AUDIT_COUNTRIES", ("GB", "US"))
    monkeypatch.setattr(index_coverage, "AUDIT_FAMILIES", ("software engineer",))
    searches = []

    def read_response(request, **_):
        searches.append(request.full_url)
        if "adzuna" in request.full_url:
            return json.dumps({"results": []})
        return json.dumps({"jobs_results": [
            {"title": "Engineer", "company_name": "Acme", "apply_options": [{"link": f"{JOBS}/1"}]}]})

    monkeypatch.setattr(job_search_apis, "read_response", read_response)
    index_coverage.after_crawl(None)
    with store.db(control=True) as conn:
        card, = conn.execute("SELECT scorecard FROM rolewatch_index.coverage_scorecards WHERE sample='audit'").fetchall()
    assert card["scorecard"]["complete"] is False
    assert card["scorecard"]["references_by_country"] == {"GB": 1, "US": 0}
    assert sum("adzuna" in url for url in searches) == 2 and len(searches) == 3


def test_index_workspace_is_bound_only_by_the_shared_daily_limit(disposable_database, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_SERPAPI_DAILY_CALL_LIMIT", "4")
    monkeypatch.setenv("ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES", "4")
    with store.bind_workspace(INDEX_WORKSPACE_ID):
        for _ in range(4):
            paid_usage.reserve_call("serpapi", job_search_apis.SERPAPI_SEARCH_COST)
        with pytest.raises(paid_usage.PaidUsageLimit):
            paid_usage.reserve_call("serpapi", job_search_apis.SERPAPI_SEARCH_COST)


def test_a_fully_failed_audit_is_not_saved_so_the_next_crawl_retries(disposable_database, monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    monkeypatch.setenv("ROLEWATCH_SERPAPI_DAILY_CALL_LIMIT", "10")
    monkeypatch.setattr(index_coverage, "AUDIT_COUNTRIES", ("GB",))

    def unavailable(request, **_):
        raise OSError("SerpApi unavailable")

    monkeypatch.setattr(job_search_apis, "read_response", unavailable)
    index_coverage.after_crawl(None)
    with store.db(control=True) as conn:
        assert conn.execute("SELECT 1 FROM rolewatch_index.coverage_scorecards WHERE sample='audit'").fetchone() is None
