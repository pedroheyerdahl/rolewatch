import json
import sys
from concurrent.futures import CancelledError
from contextlib import closing
from datetime import UTC, datetime
from queue import Full, Queue
from threading import Event, Lock
from urllib.error import HTTPError
from types import SimpleNamespace

import pytest

from rolewatch import index_crawl, source_http
from rolewatch.collector import PartialBoardRead, collect_boards


READ = datetime(2026, 12, 1, tzinfo=UTC)


def tenants(count, kind="workday", platform=False):
    return [{"id": number, "kind": kind, "url": f"https://t{number}.wd1.myworkdayjobs.com/wday/cxs/t/Careers/jobs",
             "platform": platform, "last_complete_read": READ} for number in range(count)]


@pytest.fixture
def proxies(monkeypatch):
    monkeypatch.setattr(source_http, "PROXY_OPENERS", (SimpleNamespace(), SimpleNamespace()))
    lane_of = lambda source: source_http.egress_lane(source["url"])
    return lane_of


def read_all(sources, check_cancelled=lambda: None):
    return list(index_crawl.read_lanes(sources, check_cancelled))


def test_a_stalled_lane_holds_up_no_other_lane(proxies, monkeypatch):
    monkeypatch.setattr(index_crawl, "CRAWL_CONCURRENCY", 2)
    sources = tenants(8, "workday") + tenants(6, "greenhouse")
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


@pytest.mark.parametrize("retry_completes", [False, True], ids=["partial", "complete"])
def test_retry_keeps_fresh_details_when_it_reuses_a_listing(retry_completes):
    saved = {"key": "existing"}
    fresh = saved | {"description": "Fresh detail"}
    reused, earlier = {"key": "reused"}, {"key": "earlier"}
    source = tenants(1)[0]
    starts = []

    def collect(source, *, read):
        starts.append(read.started)
        if len(starts) == 1:
            read.fetched = {posting["key"]: posting for posting in (fresh, earlier)}
            raise PartialBoardRead([fresh, earlier], HTTPError(source["url"], 429, "Throttled", None, None))
        postings = [saved.copy(), reused]
        if retry_completes:
            return postings
        raise PartialBoardRead(postings, TimeoutError())

    read, = collect_boards([(source, {})], collect, check_cancelled=lambda: None)
    assert starts == [read.started, read.started] and read.started is not None
    assert read.complete == retry_completes
    assert read.postings == ([fresh, reused] if retry_completes else [fresh, earlier, reused])
    assert set(read.fetched) == ({"existing"} if retry_completes else {"existing", "earlier"})


def test_platform_hosts_workday_proxy_ips_and_first_reads_have_lanes_of_their_own(proxies):
    greenhouse = {"id": 1, "kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/a/jobs",
                  "platform": True, "last_complete_read": None}
    employer = {"id": 2, "kind": "teamtailor", "url": "https://acme.teamtailor.com/jobs", "platform": False,
                "last_complete_read": READ}
    new = employer | {"id": 3, "last_complete_read": None}
    workday = tenants(4)
    by_ip = {ip: [source for source in workday if proxies(source) == ip] for ip in (0, 1)}
    assert index_crawl.lanes([greenhouse, new, employer, *workday]) == {
        ("host", "boards-api.greenhouse.io", index_crawl.PLATFORM_HOST_CONCURRENCY): [greenhouse],
        ("first reads", None, index_crawl.FIRST_READ_CONCURRENCY): [new],
        ("shared", None, index_crawl.CRAWL_CONCURRENCY): [employer],
        **{("workday", ip, index_crawl.WORKDAY_LANE_CONCURRENCY): sources for ip, sources in by_ip.items() if sources},
    }


def test_a_failing_consumer_stops_every_lane(proxies, monkeypatch):
    reads = []
    full = Event()

    class ObservedQueue(Queue):
        def put(self, item, *args, **kwargs):
            try:
                return super().put(item, *args, **kwargs)
            except Full:
                full.set()
                raise

    def read(source, **_):
        reads.append(source["id"])
        return []

    monkeypatch.setattr(index_crawl, "Queue", ObservedQueue)
    monkeypatch.setattr(index_crawl, "CRAWL_CONCURRENCY", 2)
    monkeypatch.setattr(index_crawl, "read_source", read)
    sources = [source | {"id": number}
               for number, source in enumerate(tenants(20) + tenants(20, "greenhouse"))]
    with closing(index_crawl.read_lanes(sources, lambda: None)) as results:
        next(results)
        assert full.wait(5), "A lane should wait when the consumer stops taking results"
    assert len(reads) < len(sources) // 2


@pytest.mark.parametrize("failure", [CancelledError, RuntimeError], ids=["lost-claim", "failed-producer"])
def test_a_lane_producer_failure_reaches_the_consumer(proxies, monkeypatch, failure):
    monkeypatch.setattr(index_crawl, "read_source", lambda source, **_: [])

    def check():
        raise failure("lane stopped")

    with pytest.raises(failure, match="lane stopped"):
        read_all(tenants(1), check)


def test_crawl_scopes_can_be_narrowed_to_pause_one_and_reject_unknown_names(monkeypatch):
    from rolewatch import index_sources

    monkeypatch.setenv("ROLEWATCH_CRAWL_SCOPES", "boards, slow")
    assert index_sources.crawl_scopes() == ("boards", "slow")
    monkeypatch.setenv("ROLEWATCH_CRAWL_SCOPES", "boards,wrokday")
    with pytest.raises(RuntimeError):
        index_sources.crawl_scopes()


def test_a_garbage_collection_pause_of_a_second_is_logged(monkeypatch, capsys):
    import gc

    from rolewatch import worker

    monkeypatch.setattr(gc, "callbacks", [])
    clock = iter((10.0, 10.5, 20.0, 23.0))
    monkeypatch.setattr(worker, "monotonic", lambda: next(clock))
    with worker.worker_memory_watch():
        for _ in range(2):  # A half-second pause is quiet, a three-second one is logged.
            gc.callbacks[0]("start", {})
            gc.callbacks[0]("stop", {"generation": 2})

    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"message": "gc_pause", "level": "warn", "generation": 2, "seconds": 3.0}]


@pytest.mark.skipif(sys.platform != "linux", reason="reads glibc and /proc")
def test_memory_freed_but_kept_by_the_allocator_goes_back_to_the_system(capsys):
    from rolewatch import worker

    held = [b"x" * 50_000 for _ in range(1200)]  # 57 MB, below the size the allocator maps on its own
    worker.trim_memory()
    del held[::2]
    worker.trim_memory()

    before, after = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert before["message"] == "worker_memory" and before["rss_mb"] > 57 and before["threads"] >= 1
    assert after["malloc_used_mb"] <= before["malloc_used_mb"] - 24
    assert after["rss_trimmed_mb"] <= after["rss_mb"] - 20


def test_a_background_job_reuses_its_slot_and_a_failure_only_delays_that_job(capsys):
    from concurrent.futures import Future

    from rolewatch import worker

    started = []

    def submit(_run, call, **kwargs):
        started.append((call, kwargs, Future()))
        return started[-1][2]

    runs = SimpleNamespace(submit=submit)
    jobs = [worker.Job("tick", "tick", worker.each_tick),
            worker.Job("chained", "chained", worker.while_progressing, "index_dedup_failed"),
            worker.Job("hourly", "hourly", worker.every(3600), "closure_audit_failed")]

    def calls():
        return [call for call, _, future in started if not future.done()]

    worker.start_due(jobs, runs, 0, 0)
    worker.start_due(jobs, runs, 5, 0)  # Each running job keeps its slot.
    assert calls() == ["tick", "chained", "hourly"] and len(started) == 3
    started[0][2].set_result(None)
    started[1][2].set_result(3)  # Progress chains the next pass.
    started[2][2].set_exception(RuntimeError("boom"))
    worker.start_due(jobs, runs, 10, 0)
    assert calls() == ["tick", "chained"]
    failure, = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert failure["message"] == "closure_audit_failed" and failure["reason"].startswith("hourly ")

    started[3][2].set_exception(RuntimeError("boom"))
    started[4][2].set_result(0)
    worker.start_due(jobs, runs, 15, 0)  # A failed tick job waits a minute, a pass without progress the next hour.
    assert calls() == []
    worker.start_due(jobs, runs, 15 + worker.FAILED_JOB_WAIT_SECONDS, 1)
    assert calls() == ["tick", "chained"]
    worker.start_due(jobs, runs, 3600, 1)
    assert calls() == ["tick", "chained", "hourly"]
