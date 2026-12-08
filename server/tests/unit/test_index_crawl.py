from concurrent.futures import CancelledError
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from rolewatch import index_crawl, source_http


def tenants(count, kind="workday"):
    return [{"id": number, "kind": kind, "url": f"https://t{number}.wd1.myworkdayjobs.com/wday/cxs/t/Careers/jobs"}
            for number in range(count)]


@pytest.fixture
def proxies(monkeypatch):
    monkeypatch.setattr(source_http, "PROXY_OPENERS", (SimpleNamespace(), SimpleNamespace()))
    lane_of = lambda source: source_http.egress_lane(source["url"])
    return lane_of


def read_all(sources, check_cancelled=lambda: None):
    return list(index_crawl.read_lanes(sources, None, {s["id"]: {} for s in sources}, check_cancelled))


def test_a_stalled_workday_proxy_lane_holds_up_no_other_lane(proxies, monkeypatch):
    sources = tenants(8) + tenants(6, "greenhouse")
    stalled = sources[0]
    lane_of = lambda source: proxies(source) if source["kind"] == "workday" else None
    lane_locks = {lane: Lock() for lane in (None, 0, 1)}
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


def test_a_failing_consumer_stops_every_lane(proxies, monkeypatch):
    reads = []

    def read(source, **_):
        reads.append(source["id"])
        return []

    monkeypatch.setattr(index_crawl, "read_source", read)
    sources = tenants(200) + tenants(200, "greenhouse")
    results = index_crawl.read_lanes(sources, None, {s["id"]: {} for s in sources}, lambda: None)
    next(results)
    results.close()  # The consumer failed while writing a result.
    assert len(reads) < len(sources) // 2


def test_a_lost_crawl_claim_stops_the_crawl(proxies, monkeypatch):
    monkeypatch.setattr(index_crawl, "read_source", lambda source, **_: [])

    def lost():
        raise CancelledError

    with pytest.raises(CancelledError):
        read_all(tenants(5), lost)
