"""Hourly snapshots and cadence replay. Reads public sources and writes only local observations."""
import argparse
import csv
import json
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import mean, median
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit

from .. import index_version, source_http, store
from ..boards import ADAPTERS
from ..collector import DetailHistory, PartialBoardRead, collect, collect_changes

HOUR = timedelta(hours=1)
CADENCES = (1, 2, 4, 6)


class SampleStopped(RuntimeError):
    """A sample ended without a complete observation."""


class Sampler:
    def __init__(self):
        self.hosts = defaultdict(Lock)
        self.stopped_hosts = {}
        self.known = defaultdict(dict)
        self.absent = defaultdict(dict)
        self.cursors = {}

    def read(self, source, hour):  # noqa: C901
        kind, source_id = source["kind"], source["id"]
        adapter = ADAPTERS.get(kind)
        # Workday's own transport bypasses request_slot. The current route already fails the throttling stop rule.
        unsupported = {"workday": "Workday transport is challenged", "extracted": "No frozen extractor"}
        requests, started = 0, monotonic()
        deadline = hour + HOUR
        known = self.known[source_id]
        outcomes = {}

        @contextmanager
        def slot(url):
            nonlocal requests
            host = urlsplit(url).hostname
            with self.hosts[host]:
                if reason := self.stopped_hosts.get(host):
                    raise SampleStopped(reason)
                if datetime.now(UTC) >= deadline:
                    raise SampleStopped("Hourly deadline elapsed")
                requests += 1
                try:
                    yield
                except HTTPError as error:
                    challenge = (error.headers or {}).get("cf-mitigated") == "challenge"
                    if error.code not in (429, 503) and not challenge:
                        raise
                    reason = "Managed challenge" if challenge else f"HTTP {error.code}"
                    self.stopped_hosts[host] = reason
                    error.close()
                    raise SampleStopped(reason) from None
                finally:
                    sleep(1)

        snapshot, error = None, None
        token = source_http.request_slot.set(slot)
        try:
            if reason := source.get("blocked_reason") or unsupported.get(kind):
                raise SampleStopped(reason)
            if adapter is None:
                raise SampleStopped("Unsupported adapter")
            if adapter.read_changes:
                postings = dict(known)
                cursor = self.cursors.get(source_id)
                for additions, removals, through in collect_changes(source, cursor):
                    postings.update((posting["key"], posting) for posting in additions)
                    for key in removals or ():
                        postings.pop(key, None)
                    cursor = through or cursor
                self.cursors[source_id] = cursor
            else:
                refresh = lambda key: key in known and adapter.expired(known[key]["raw"])
                history = DetailHistory(known, refresh, self.absent[source_id])
                postings = {posting["key"]: posting for posting in collect(source, history=history, outcomes=outcomes)}
                self.absent[source_id].update(dict.fromkeys(outcomes.get("without_posting", ()), False))
            if adapter.read_changes or (adapter.fetch_detail and not adapter.read_board):
                self.known[source_id] = postings
            if outcomes.get("unread_details"):
                raise SampleStopped("Detail limit deferred postings")
            if datetime.now(UTC) >= deadline:
                raise SampleStopped("Hourly deadline elapsed")
            snapshot = {store.posting_id(posting): index_version.posting_version(kind, posting) for posting in postings.values()}
        except PartialBoardRead as exc:
            known.update((posting["key"], posting) for posting in exc.postings)
            error = str(exc.__cause__) if isinstance(exc.__cause__, SampleStopped) else type(exc).__name__
        except Exception as exc:
            # Error text from an adapter can include an employer URL or posting text.
            error = str(exc) if isinstance(exc, SampleStopped) else type(exc).__name__
        finally:
            source_http.request_slot.reset(token)
        return {"source": source_id, "kind": kind, "hour": hour.isoformat(), "requests": requests,
                "read_s": round(monotonic() - started, 3), "jobs": snapshot, "error": error}


def sample(roster, hours, output):
    sampler = Sampler()
    now = datetime.now(UTC)
    first = now.replace(minute=0, second=0, microsecond=0) + HOUR
    with output.open("x", encoding="utf-8", buffering=1) as stream, ThreadPoolExecutor(max_workers=4) as pool:
        for number in range(hours + 1):
            hour = first + number * HOUR
            sleep(max(0, (hour - datetime.now(UTC)).total_seconds()))
            reads = [pool.submit(sampler.read, source, hour) for source in roster]
            for read in as_completed(reads):
                stream.write(json.dumps(read.result(), separators=(",", ":")) + "\n")


def replay(frames, slots):
    """Score intervals beginning inside the window. Hours are measured from first hourly detection."""
    active = None
    result = {"opened": 0, "closed": 0, "missed": 0, "delays": [], "censored": 0}
    for hour, present in enumerate(frames):
        if present is None:
            result["censored"] += sum(start is not None and seen is None for start, seen in (active or {}).values())
            active = None
            continue
        if active is None:
            active = dict.fromkeys(present, (None, None))
            continue
        for key in active.keys() - present:
            start, seen = active.pop(key)
            result["closed"] += 1
            if start is not None and seen is None:
                result["missed"] += 1
        for key in present - active.keys():
            active[key] = hour, None
            result["opened"] += 1
        if hour in slots:
            for key, (start, seen) in active.items():
                if start is not None and seen is None:
                    active[key] = start, hour
                    result["delays"].append(hour - start)
    result["censored"] += sum(start is not None and seen is None for start, seen in (active or {}).values())
    return result


def schedule(rows, slots_per_day):
    return {hour for hour, row in enumerate(rows)
            if row["jobs"] is not None and (datetime.fromisoformat(row["hour"]).hour - 5) % (24 // slots_per_day) == 0}


def estimate_cost(rows, slots, floor):
    # A later poll still fetches many of the details discovered during the skipped hours. Charge the estimated
    # listing floor once per slot and carry detail work forward. This counts even details that closed between slots.
    if not slots:
        return Counter()
    adapter = ADAPTERS[rows[0]["kind"]]
    if not adapter.read_changes and (not adapter.fetch_detail or adapter.read_board):
        return Counter({metric: sum(rows[slot][metric] for slot in slots) for metric in ("requests", "read_s")})
    stop = max(slots)
    return Counter({metric: len(slots) * floor[metric] + sum(max(0, row[metric] - floor[metric])
                                                            for row in rows[1:stop + 1] if row["jobs"] is not None)
                    for metric in ("requests", "read_s")})


def score(panel, cadence, floors):
    totals, delays = Counter(), []
    for source, rows in panel.items():
        slots = schedule(rows, cadence[source])
        result = replay([None if row["jobs"] is None else set(row["jobs"]) for row in rows], slots)
        delays.extend(result.pop("delays"))
        totals.update(result)
        totals.update(estimate_cost(rows, slots - {0}, floors[source]))
    return {"requests": 0, "read_s": 0} | dict(totals) | {"detected": len(delays), "total_delay_h": sum(delays),
                           "median_delay_h": median(delays) if delays else None,
                           "p90_delay_h": sorted(delays)[(9 * len(delays) - 1) // 10] if delays else None}


def adaptive_score(panel, rates, floors, baseline_requests):
    # Prioritize using the training day. Holdout request counts select the blend of the two resulting schedules
    # that brackets the uniform budget. Misses and delays play no part in selecting that blend.
    cadence = dict.fromkeys(panel, 1)
    lower = score(panel, cadence, floors)
    for source in sorted(panel, key=lambda key: (-rates[key], key)):
        cadence[source] = 4
        upper = score(panel, cadence, floors)
        if upper["requests"] > baseline_requests:
            share = (baseline_requests - lower["requests"]) / (upper["requests"] - lower["requests"])
            return {"requests": baseline_requests, "higher_schedule_share": share, "higher_schedule": cadence,
                    "marginal_source": source, **{
                        key: lower.get(key, 0) * (1 - share) + upper.get(key, 0) * share
                        for key in ("missed", "censored", "detected", "total_delay_h", "read_s")
                    }}
        lower = upper
    return lower | {"higher_schedule_share": 0, "higher_schedule": cadence}


def report(rows):
    by_kind = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        by_kind[row["kind"]][row["source"]][datetime.fromisoformat(row["hour"])] = row
    if not by_kind:
        return {"hours": 0, "kinds": {}}
    start = min(hour for kind in by_kind.values() for series in kind.values() for hour in series)
    end = max(hour for kind in by_kind.values() for series in kind.values() for hour in series)
    hours = int((end - start) / HOUR)
    output = {"start": start.isoformat(), "end": end.isoformat(), "hours": hours, "kinds": {}}
    for kind, sources in sorted(by_kind.items()):
        errors = Counter(row["error"] for series in sources.values() for row in series.values() if row["error"])
        item = output["kinds"][kind] = {"sampled": len(sources), "complete": 0, "scored": 0,
                                         "holdout_source_hours_missing": 0, "errors": dict(errors)}
        if hours < 72:
            continue
        test, floors, rates, content_rates = {}, {}, {}, {}
        for source, series in sources.items():
            timestamps = (start + hour * HOUR for hour in range(hours + 1))
            timeline = [series.get(hour, {"kind": kind, "hour": hour.isoformat(), "jobs": None}) for hour in timestamps]
            train, held_out = timeline[:25], timeline[24:]
            gaps = sum(row["jobs"] is None for row in held_out)
            item["holdout_source_hours_missing"] += gaps
            pairs = [(a, b) for a, b in zip(train, train[1:]) if a["jobs"] is not None and b["jobs"] is not None]
            if not pairs or not any(a["jobs"] is not None and b["jobs"] is not None
                                    for a, b in zip(held_out, held_out[1:])):
                continue
            item["complete"] += not gaps
            test[source] = held_out
            rates[source] = mean(a["jobs"].keys() != b["jobs"].keys() for a, b in pairs)
            content_rates[source] = mean(a["jobs"] != b["jobs"] for a, b in pairs)
            floors[source] = {metric: min(b[metric] for _, b in pairs) for metric in ("requests", "read_s")}
            if ADAPTERS[kind].read_changes:
                # The stream rereads an overlap on each poll and then covers the elapsed hourly windows.
                floors[source]["read_s"] /= max(1, floors[source]["requests"])
                floors[source]["requests"] = 1
        item["scored"] = len(test)
        if not test:
            continue
        item["change_rates"] = rates
        item["content_change_rates"] = content_rates
        item["cadences"] = {str(slots): score(test, dict.fromkeys(test, slots), floors) for slots in CADENCES}
        item["baseline_by_day"] = [
            score({source: series[hour:hour + 25] for source, series in test.items()}, dict.fromkeys(test, 2), floors)
            for hour in range(0, hours - 47, 24)
        ]
        item["adaptive"] = adaptive_score(test, rates, floors, item["cadences"]["2"]["requests"])
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sampling = commands.add_parser("sample")
    sampling.add_argument("roster", type=Path, help="CSV with source id, kind, name and url")
    sampling.add_argument("output", type=Path)
    sampling.add_argument("--hours", type=int, default=72)
    summary = commands.add_parser("report")
    summary.add_argument("observations", type=Path)
    args = parser.parse_args(argv)
    if args.command == "sample":
        if args.hours < 1:
            parser.error("--hours must be positive")
        with args.roster.open(encoding="utf-8") as stream:
            roster = list(csv.DictReader(stream))
        if not roster:
            parser.error("The roster has no sources")
        if len({source["id"] for source in roster}) != len(roster):
            parser.error("The roster must list each source ID once")
        sample(roster, args.hours, args.output)
    else:
        with args.observations.open(encoding="utf-8") as stream:
            print(json.dumps(report(json.loads(line) for line in stream), indent=2))


if __name__ == "__main__":
    main()
