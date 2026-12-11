from concurrent.futures import CancelledError
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from rolewatch import index_crawl, source_http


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


def test_garbage_collection_is_tuned_and_a_long_pause_is_logged(monkeypatch):
    import gc

    from unittest.mock import Mock

    from rolewatch import worker

    monkeypatch.setattr(gc, "callbacks", [])
    monkeypatch.setattr(worker, "event", Mock())
    thresholds = gc.get_threshold()
    try:
        worker.tune_garbage_collection()
        assert gc.get_threshold()[2] >= 100_000
        log_pause = gc.callbacks[0]
        clock = iter((10.0, 10.5, 20.0, 23.0))
        monkeypatch.setattr(worker.time, "monotonic", lambda: next(clock))
        log_pause("start", {})
        log_pause("stop", {"generation": 2})
        worker.event.assert_not_called()
        log_pause("start", {})
        log_pause("stop", {"generation": 2})
        worker.event.assert_called_once_with("gc_pause", level="warn", generation=2, seconds=3.0)
    finally:
        gc.set_threshold(*thresholds)
