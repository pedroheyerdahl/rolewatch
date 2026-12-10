import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from rolewatch import description_facts, index_coverage, index_crawl, index_dedup, index_store, index_version, job_search_apis, paid_usage, source_http, store
from rolewatch.config import INDEX_WORKSPACE_ID
from rolewatch.evals import __main__ as evals
from rolewatch.evals import location_bench
from rolewatch.evals.targets import index_coverage as coverage_target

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
    monkeypatch.setattr(coverage_target, "MISSES_ROOT", tmp_path / "misses")
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
    now = datetime.now(UTC)
    index_crawl.crawl_tick(uuid4(), "boards", now=now)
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
    index_crawl.crawl_tick(uuid4(), "boards", now=datetime.now(UTC))
    with store.db(control=True) as conn:
        first_seen = conn.execute("SELECT first_seen FROM rolewatch_index.openings").fetchone()["first_seen"]

        def lookup(found_at):
            find = index_coverage.reference("user_finds", f"{JOBS}/1", "Acme", "Engineer 1", found_at=found_at)
            return index_coverage.lookup_all(conn, [find])[0]

        assert lookup(first_seen - timedelta(hours=20))["found"]
        assert lookup(first_seen - timedelta(hours=30)) == {"found": False, "reason": "not_open_when_found"}
        conn.execute("UPDATE rolewatch_index.openings SET state='closed', closed_at=%s", (first_seen + timedelta(hours=1),))
        assert lookup(first_seen + timedelta(hours=2)) == {"found": False, "reason": "not_open_when_found"}

    # The employer reposts the job under a new requisition that dedup has not merged. The find counts against the repost.
    monkeypatch.setattr(index_dedup, "dedup_new_openings", lambda check: {})
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [{**listing(2), "title": "Engineer 1"}]})
    index_crawl.crawl_tick(uuid4(), "boards", now=datetime.now(UTC) + timedelta(hours=12))
    with store.db(control=True) as conn:
        assert lookup(first_seen + timedelta(hours=2)) == {"found": True, "matched_by": "employer_title",
                                                           "index_state": "open"}


def test_worker_scores_user_finds_after_each_crawl(disposable_database, monkeypatch):
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [listing(1)]})
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
    index_crawl.crawl_tick(uuid4(), "boards", now=datetime.now(UTC))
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
    index_crawl.crawl_tick(uuid4(), "boards", now=now)
    index_crawl.crawl_tick(uuid4(), "boards", now=now + timedelta(hours=12))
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


def gate_scorecard(references, recall, kinds=()):
    return {"recall": {"found": round(references * recall), "references": references, "recall": recall},
            "recall_by": {"source_kind": {kind: {"references": count, "recall": share} for kind, count, share in kinds}}}


def test_the_gate_reads_the_latest_scorecard_and_names_what_failed(disposable_database):
    good = gate_scorecard(600, 0.97, [("workday", 40, 0.1), ("greenhouse", 300, 0.98)])
    weak = gate_scorecard(600, 0.97, [("workday", 60, 0.5)])

    def latest(*scorecards, newest_age=0):
        with store.db(control=True) as conn:
            conn.execute("DELETE FROM rolewatch_index.coverage_scorecards")
            for age, scorecard in enumerate(reversed(scorecards)):
                conn.execute("""INSERT INTO rolewatch_index.coverage_scorecards (sample,scorecard,created_at)
                                VALUES ('user_finds',%s,now() - make_interval(hours => %s))""",
                             (index_store.Jsonb(scorecard), age + newest_age))
            return index_coverage.gate(conn)

    assert latest()["failures"] == ["no scorecard"]
    # Workday's 40 references are under the kind minimum, so they do not fail the scorecard.
    result = latest(weak, good)
    assert (result["holds"], result["failures"]) == (True, [])
    assert latest(good, weak)["failures"] == ["workday 50.0% of 60"]
    # A passing scorecard stops counting once scoring has stopped for longer than two days.
    assert latest(good, newest_age=49)["holds"] is False
    assert index_coverage.failures(gate_scorecard(499, 1.0)) == ["only 499 verified openings, need 500"]


def test_user_finds_count_only_since_the_first_crawl_and_at_their_latest_find(disposable_database, monkeypatch):
    monkeypatch.setattr(index_coverage, "BOARDS_REGISTERED_AT_FIND", datetime.now(UTC))
    late_board = "https://boards-api.greenhouse.io/v1/boards/latecomer/jobs"
    workspace = uuid4()
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'user_alice')", (workspace,))
        conn.execute("""INSERT INTO rolewatch_index.crawl_runs (slot,state,started_at,scope)
                        VALUES (now() - interval '3 days','complete',now() - interval '3 days','boards')""")
    with store.bind_workspace(workspace), store.db() as conn:
        for number, ages in ((1, (5, 1)), (2, (5,)), (3, (1,))):
            url = f"{JOBS}/{number}"
            conn.execute("""INSERT INTO jobs (id,title,company,url,current_version,posting)
                            VALUES (%s,%s,'Acme',%s,'v',%s)""",
                         (str(number), f"Engineer {number}", url, index_store.Jsonb({"location": "Remote"})))
            for age in ages:
                run_id = store.enqueue_run(conn, "search", created_at=datetime.now(UTC) - timedelta(days=age))
                conn.execute("""INSERT INTO discovery_leads (run_id,url,title,highlight,query,state,job_id,board)
                                VALUES (%s,%s,'Engineer','','query','verified',%s,%s)""",
                             (run_id, url, str(number),
                              index_store.Jsonb({"kind": "greenhouse", "url": late_board}) if number == 3 else None))
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", late_board, "Latecomer", "workspace")
        found, = index_coverage.user_finds_references(conn)
        latest = conn.execute("""SELECT max(r.created_at) AS at FROM runs r JOIN discovery_leads l ON l.run_id=r.id
                                 WHERE l.url=%s""", (f"{JOBS}/1",)).fetchone()["at"]
    # Engineer 2 was found only before the index existed, Engineer 3 on a board the index registered only after the
    # find, and Engineer 1 counts at its latest find.
    assert (found["url"], found["found_at"]) == (f"{JOBS}/1", latest.isoformat())


def test_a_find_matches_an_indexed_title_whose_case_folds_differently_in_python_and_postgres(disposable_database, monkeypatch):
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [{**listing(1), "title": "İş Analisti"}]})
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
    index_crawl.crawl_tick(uuid4(), "boards", now=datetime.now(UTC))
    find = index_coverage.reference("user_finds", "https://aggregator.example/1", "Acme", "İş Analisti", "Remote")
    with store.db(control=True) as conn:
        assert index_coverage.lookup_all(conn, [find])[0]["matched_by"] == "employer_title"


@pytest.mark.parametrize("use_span", [False, True], ids=["literal_quote", "private_quote"])
def test_the_location_panel_is_built_from_the_index_and_refuses_text_that_lost_its_labeled_quote(
        disposable_database, monkeypatch, tmp_path, use_span):
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: {"jobs": [{**listing(1), "content": "This is a hybrid role."}]})
    monkeypatch.setattr(location_bench, "private_path", lambda path: path)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
    index_crawl.crawl_tick(uuid4(), "boards", now=datetime.now(UTC))
    with store.db(control=True) as conn:
        posting = conn.execute("SELECT opening_id,posting FROM rolewatch_index.posting_versions").fetchone()
    claim = {"value": {"mode": "hybrid", "hiring_area": None, "worksites": [], "attendance": None,
                       "located_utc_range": None}, "source": "description", "ref": "description", "quote": "This is a hybrid role"}
    if use_span:
        claim["quote_span"] = [0, len(claim.pop("quote"))]
    labels = tmp_path / "labels.json"
    case = {"id": f"prod:{posting['opening_id']}", "text_digest": description_facts.read_key(posting["posting"]), "group": "g",
            "split": "prod", "expected_facts": {"work_options": {"claims": [claim]}}}
    labels.write_text(json.dumps({"version": "v", "steps": ["description_location"], "cases": [case]}))
    monkeypatch.setattr(location_bench, "LABELS", labels)
    with store.db(control=True) as conn:
        assert location_bench.build(conn, tmp_path / "panel.json") == 1
        panel = json.loads((tmp_path / "panel.json").read_text())
        assert panel["cases"][0]["posting"]["description"] == "This is a hybrid role."
        assert panel["cases"][0]["expected_facts"]["work_options"]["claims"][0]["quote"] == "This is a hybrid role"
        assert panel["private"] is True
        # A version rekey or a moved opening leaves the pinned text intact.
        conn.execute("UPDATE rolewatch_index.posting_versions SET version='new-version-key'")
        labels.write_text(json.dumps({"version": "v", "cases": [case | {"id": "prod:999999"}]}))
        assert location_bench.build(conn, tmp_path / "merged.json") == 1
        labels.write_text(json.dumps({"version": "v", "cases": [case | {"text_digest": "an older text digest"}]}))
        with pytest.raises(ValueError, match="no saved posting with its labeled text"):
            location_bench.build(conn, tmp_path / "other.json")


def test_workday_recall_splits_by_the_read_path_that_saw_each_find_in_time(disposable_database):
    site = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers/jobs"
    found_at = datetime.now(UTC) - timedelta(hours=1)

    def posting(requisition):
        return {"key": f"workday:acme.wd1.myworkdayjobs.com:acme:{requisition.lower()}", "title": requisition,
                "url": f"https://acme.wd1.myworkdayjobs.com/Careers/job/Remote/{requisition}_{requisition}",
                "company": "Acme", "location": "Remote", "description": "Build things."}

    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", site, "Acme", "workday_feed")
        source_id = conn.execute("SELECT id FROM rolewatch_index.sources").fetchone()["id"]

        def sighting(requisition, seen_at=None):
            saved = posting(requisition)
            index_store.upsert_posting(conn, source_id, saved, version=index_version.posting_version("workday", saved),
                                       facts=index_version.read_board_facts("workday", saved), seen_at=seen_at)

        sighting("R1", found_at)  # The file only.
        sighting("R2")  # Our reads only.
        sighting("R3", found_at)
        sighting("R3")  # Both.
        conn.execute("UPDATE rolewatch_index.openings SET first_seen=%s", (found_at,))
        # Our reads saw R2 only after its find's window: the index held it open in time, by no path that counts.
        conn.execute("UPDATE rolewatch_index.posting_presence SET read_first_seen=%s WHERE posting_key LIKE '%%r2'",
                     (found_at + timedelta(days=2),))
        refs = [index_coverage.reference("user_finds", posting(requisition)["url"], "Acme", requisition,
                                         found_at=found_at) for requisition in ("R1", "R2", "R3", "R4")]
        rows = [index_coverage.scored(ref, result)
                for ref, result in zip(refs, index_coverage.lookup_all(conn, refs))]

    assert [row.get("paths") for row in rows] == [["file"], [], ["file", "reads"], None]
    assert index_coverage.workday_paths(rows) == {
        "references": 4, "file_only": {"found": 1, "recall": 0.25}, "reads_only": {"found": 0, "recall": 0.0},
        "both": {"found": 1, "recall": 0.25}, "union": {"found": 2, "recall": 0.5}}
