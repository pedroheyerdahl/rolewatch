import json
import sys
from concurrent.futures import CancelledError
from contextlib import nullcontext
from datetime import UTC, datetime
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from rolewatch import index_crawl, source_http
from rolewatch.collector import PartialBoardRead


def tenants(count, kind="workday", platform=False):
    return [{"id": number, "kind": kind, "url": f"https://t{number}.wd1.myworkdayjobs.com/wday/cxs/t/Careers/jobs",
             "platform": platform} for number in range(count)]


@pytest.fixture
def proxies(monkeypatch):
    monkeypatch.setattr(source_http, "PROXY_OPENERS", (SimpleNamespace(), SimpleNamespace()))
    lane_of = lambda source: source_http.egress_lane(source["url"])
    return lane_of


def read_all(sources, check_cancelled=lambda: None):
    return list(index_crawl.read_lanes(sources, {s["id"]: {} for s in sources}, check_cancelled))


def test_watched_greenhouse_pay_rotates_failed_details_and_reuses_success(monkeypatch):
    source = tenants(1, "greenhouse")[0] | {"watched": True}
    postings = [{"key": f"posting-{i}", "raw": {"updated_at": "revision"}} for i in range(6)]
    known, attempted = {}, []
    monkeypatch.setattr(index_crawl, "collect", lambda _: list(postings))
    monkeypatch.setattr(index_crawl, "db", lambda **_: nullcontext())
    monkeypatch.setattr(index_crawl.index_store, "greenhouse_pay_revisions", lambda *_: known)

    def enrich(_, posting):
        attempted.append(posting["key"])
        if posting["key"] != "posting-5":
            raise TimeoutError("detail timeout")
        pay = [{"min_cents": 10000000, "max_cents": 12000000, "currency_type": "USD", "title": "US"}]
        return posting | {"raw": {**posting["raw"], "pay_input_ranges": pay}}

    monkeypatch.setattr(index_crawl, "enrich_greenhouse_pay", enrich)
    first, second = (datetime(2026, 12, 12, 0, 0, n, tzinfo=UTC) for n in (0, 1))
    index_crawl.read_source(source, outcomes={"started": first})
    assert len(attempted) == 5 and "posting-5" not in attempted
    enriched = index_crawl.read_source(source, outcomes={"started": second})[-1]
    assert attempted.count("posting-5") == 1 and len(attempted) == 10
    known[enriched["key"]] = (enriched["raw"]["updated_at"], enriched["raw"]["pay_input_ranges"])
    index_crawl.read_source(source, outcomes={"started": second})
    assert attempted.count("posting-5") == 1


@pytest.mark.parametrize("kind", ["workday", "extracted"])
def test_a_stalled_lane_holds_up_no_other_lane(proxies, monkeypatch, kind):
    monkeypatch.setattr(index_crawl, "CRAWL_CONCURRENCY", 2)
    sources = tenants(8, kind) + tenants(6, "greenhouse")
    stalled = sources[0]

    def lane_of(source):
        if source["kind"] == "workday":
            return proxies(source)
        return source["kind"]

    lane_locks = {lane_of(source): Lock() for source in sources}
    elsewhere = [source for source in sources if lane_of(source) != lane_of(stalled)]
    released, finished, waited = Event(), [], []

    def read(source, **_):
        if source is stalled:
            with lane_locks[lane_of(source)]:  # The proxy's request slot, held for the whole slow read.
                waited.append(released.wait(5))
        elif lane_of(source) == lane_of(stalled):
            with lane_locks[lane_of(source)]:
                pass
        else:
            finished.append(source["id"])
            if len(finished) == len(elsewhere):
                released.set()  # Every source outside the stalled lane finished while it was still reading.
        return []

    monkeypatch.setattr(index_crawl, "read_source", read)
    assert len(read_all(sources)) == len(sources)
    assert waited == [True]


def test_partial_retry_saves_fetched_details_when_it_reuses_a_listing(monkeypatch):
    saved = {"key": "existing"}
    fresh = saved | {"description": "Fresh detail"}
    reused = {"key": "reused"}
    pages = {"started": datetime.now(UTC)}
    postings = [saved, reused]
    known = {posting["key"]: posting for posting in postings}
    index_crawl._record_fetched(pages, [fresh], known)
    index_crawl._record_fetched(pages, postings, known)
    record = Mock(return_value={})
    monkeypatch.setattr(index_crawl.index_store, "record_source_read", record)
    index_crawl.save_read({}, tenants(1)[0], 0, postings, PartialBoardRead(postings, TimeoutError()), pages)
    assert record.call_args.args[2] == [fresh, reused]
    assert set(record.call_args.kwargs["fetched"]) == {"existing"}


def test_platform_hosts_and_workday_proxy_ips_read_in_lanes_of_their_own(proxies):
    greenhouse = {"id": 1, "kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/a/jobs",
                  "platform": True}
    employer = {"id": 2, "kind": "teamtailor", "url": "https://acme.teamtailor.com/jobs", "platform": False}
    workday = tenants(4)
    by_ip = {ip: [source for source in workday if proxies(source) == ip] for ip in (0, 1)}
    assert index_crawl.lanes([greenhouse, employer, *workday]) == {
        ("host", "boards-api.greenhouse.io", index_crawl.PLATFORM_HOST_CONCURRENCY): [greenhouse],
        ("shared", None, index_crawl.CRAWL_CONCURRENCY): [employer],
        **{("workday", ip, index_crawl.WORKDAY_LANE_CONCURRENCY): sources for ip, sources in by_ip.items() if sources},
    }


def test_a_failing_consumer_stops_every_lane(proxies, monkeypatch):
    reads = []

    def read(source, **_):
        reads.append(source["id"])
        return []

    monkeypatch.setattr(index_crawl, "read_source", read)
    sources = tenants(200) + tenants(200, "greenhouse")
    results = index_crawl.read_lanes(sources, {s["id"]: {} for s in sources}, lambda: None)
    next(results)
    results.close()  # The consumer failed while writing a result.
    assert len(reads) < len(sources) // 2


def test_a_lost_crawl_claim_stops_the_crawl(proxies, monkeypatch):
    monkeypatch.setattr(index_crawl, "read_source", lambda source, **_: [])

    def lost():
        raise CancelledError

    with pytest.raises(CancelledError):
        read_all(tenants(5), lost)


def test_crawl_scopes_can_be_narrowed_to_pause_one_and_reject_unknown_names(monkeypatch):
    from rolewatch import index_store

    monkeypatch.setenv("ROLEWATCH_CRAWL_SCOPES", "boards, slow")
    assert index_store.crawl_scopes() == ("boards", "slow")
    monkeypatch.setenv("ROLEWATCH_CRAWL_SCOPES", "boards,wrokday")
    with pytest.raises(RuntimeError):
        index_store.crawl_scopes()


def test_a_garbage_collection_pause_of_a_second_is_logged(monkeypatch, capsys):
    import gc

    from rolewatch import worker

    monkeypatch.setattr(gc, "callbacks", [])
    clock = iter((10.0, 10.5, 20.0, 23.0))
    monkeypatch.setattr(worker, "monotonic", lambda: next(clock))
    with worker.worker_garbage_collection():
        assert gc.get_threshold() == (700, 10, 1_000_000)
        for _ in range(2):  # A half-second pause is quiet, a three-second one is logged.
            gc.callbacks[0]("start", {})
            gc.callbacks[0]("stop", {"generation": 2})

    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"message": "gc_pause", "level": "warn", "generation": 2, "seconds": 3.0}]


@pytest.mark.skipif(sys.platform != "linux", reason="reads glibc and /proc")
def test_the_memory_report_tells_memory_in_use_from_memory_the_allocator_keeps(capsys):
    from rolewatch import worker

    held = [bytes(50_000) for _ in range(400)]  # 19 MB, below the size the allocator maps on its own
    worker.memory_report()
    del held[::2]
    worker.memory_report()

    before, after = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert before["message"] == "worker_memory" and before["rss_mb"] > 19 and before["threads"] >= 1
    assert after["malloc_used_mb"] <= before["malloc_used_mb"] - 8
    assert after["malloc_free_mb"] >= before["malloc_free_mb"] + 8


@pytest.mark.skipif(sys.platform != "linux", reason="reads glibc and /proc")
def test_the_scheduled_collection_frees_a_cycle_the_worker_thresholds_leave(capsys):
    import gc
    import weakref

    from rolewatch import worker

    class Read:
        pass

    with worker.worker_garbage_collection():
        read = Read()
        read.itself = read
        gc.collect()  # The read lives long enough to reach the oldest generation, like a board's.
        gone = weakref.ref(read)
        del read
        gc.collect(1)  # The young generations' collections, the only ones the worker's thresholds allow.
        assert gone() is not None
        worker.collect_garbage()

    assert gone() is None
    before, after = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert "collected" not in before and after["collected"] >= 1
    assert f"{Read.__module__}.{Read.__qualname__}=1" in after["kinds"].split()


@pytest.mark.skipif(sys.platform != "linux", reason="reads glibc and /proc")
def test_a_collection_that_pauses_the_worker_too_long_is_the_last(monkeypatch, capsys):
    from rolewatch import stops, worker

    pauses = iter((1, 11))  # A third collection would raise and end the reports.
    monkeypatch.setattr(worker, "collect_garbage", lambda: next(pauses))
    monkeypatch.setattr(worker, "MEMORY_REPORT_SECONDS", 0.01)
    reported, memory_report = Event(), worker.memory_report
    monkeypatch.setattr(worker, "memory_report", lambda: (memory_report(), reported.set()))
    with worker.worker_garbage_collection():
        assert reported.wait(5)

    stopped, report = (json.loads(line) for line in capsys.readouterr().out.splitlines()[:2])
    assert stopped == {"message": "gc_collections_stopped", "level": "warn", "seconds": 11}
    assert report["message"] == "worker_memory" and "collected" not in report
    assert "gc_collections_stopped" in stops.STOPS
