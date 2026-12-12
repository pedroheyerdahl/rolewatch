from datetime import UTC, datetime
from urllib.error import HTTPError

import pytest

from rolewatch import source_http
from rolewatch.evals import index_cadence
from rolewatch.evals.index_cadence import estimate_cost, replay


def test_sampling_rejects_duplicate_source_ids(tmp_path, capsys, monkeypatch):
    roster, output = tmp_path / "roster.csv", tmp_path / "observations.jsonl"
    roster.write_text("id,kind,name,url\n1,jsonld,A,https://a.example/jobs\n1,jsonld,A,https://a.example/jobs\n")
    monkeypatch.setattr(index_cadence, "sample", lambda *_: pytest.fail("Duplicate sources reached the sampler"))

    with pytest.raises(SystemExit) as error:
        index_cadence.main(["sample", str(roster), str(output)])

    assert error.value.code == 2
    assert "The roster must list each source ID once" in capsys.readouterr().err


def test_replay_counts_short_lived_openings_and_detection_delay():
    # A present-at-baseline job is left-censored. A job still open at the end can be right-censored.
    frames = [{"old"}, {"short"}, set(), {"long"}, {"long"}, {"long", "late"}]
    assert replay(frames, {0, 4}) == {"opened": 3, "closed": 2, "missed": 1, "delays": [1], "censored": 1}


def test_replay_counts_reopenings_separately():
    assert replay([set(), {"a"}, set(), {"a"}, set()], {0, 1, 4}) == {
        "opened": 2, "closed": 2, "missed": 1, "delays": [0], "censored": 0,
    }



def test_slower_detail_crawl_keeps_detail_work_from_skipped_hours():
    rows = [{"kind": "smartrecruiters", "jobs": {}, "requests": count, "read_s": count}
            for count in (1, 3, 1, 4)]
    assert estimate_cost(rows, {3}, {"requests": 1, "read_s": 1}) == {"requests": 6, "read_s": 6}
    assert estimate_cost(rows, {1, 3}, {"requests": 1, "read_s": 1}) == {"requests": 7, "read_s": 7}


def test_throttling_stops_requests_to_that_host_only(monkeypatch):
    calls = []

    def collect(source, **_):
        url = source["url"]
        with source_http.request_slot.get()(url):
            calls.append(url)
            if url.endswith("first"):
                raise HTTPError(url, 429, "Rate limited", {}, None)
        return []

    monkeypatch.setattr(index_cadence, "collect", collect)
    monkeypatch.setattr(index_cadence, "sleep", lambda _: None)
    sampler = index_cadence.Sampler()
    hour = datetime.now(UTC)
    source = {"kind": "jsonld", "id": "1", "url": "https://a.example/first"}

    assert sampler.read(source, hour)["error"] == "HTTP 429"
    blocked = sampler.read(source | {"id": "2", "url": "https://a.example/second"}, hour)
    assert (blocked["error"], blocked["requests"]) == ("HTTP 429", 0)
    assert sampler.read(source | {"id": "3", "url": "https://b.example/third"}, hour)["jobs"] == {}
    assert calls == ["https://a.example/first", "https://b.example/third"]


def test_report_scores_continuous_holdout_at_the_same_request_count():
    start = datetime(2026, 12, 9, 5, tzinfo=UTC)
    rows = []
    for hour in range(73):
        for source, change_at in (("fast", 1), ("slow", None), ("gap", 48)):
            jobs = {"opening": "content"} if source == "fast" and hour % 2 else {}
            rows.append({"source": source, "kind": "greenhouse", "hour": (start + hour * index_cadence.HOUR).isoformat(),
                         "jobs": None if hour == change_at else jobs, "requests": 1, "read_s": 1,
                         "error": "Failed read" if hour == change_at else None})

    kind = index_cadence.report(rows)["kinds"]["greenhouse"]
    assert kind["sampled"] == 3
    assert kind["complete"] == 2
    assert kind["scored"] == 3
    assert kind["holdout_source_hours_missing"] == 1
    assert kind["change_rates"] == {"fast": 1, "gap": 0, "slow": 0}
    assert len(kind["baseline_by_day"]) == 2
    assert kind["adaptive"]["requests"] == kind["cadences"]["2"]["requests"] == 11
    assert kind["adaptive"]["higher_schedule"]["fast"] == 4



def test_a_gap_censors_an_unseen_opening_instead_of_counting_a_closure():
    result = replay([set(), {"before"}, None, {"after"}, set()], {2, 4})
    assert result == {"opened": 1, "closed": 1, "missed": 0, "delays": [], "censored": 1}
