#!/usr/bin/env python3
"""Exercise the real HTTP/worker path against synthetic labels.

Run with an empty Rolewatch database. Use --restart-worker to test persisted review.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from rolewatch.demo import DEMO_LABELS, DEMO_SOURCES, demo_postings
from rolewatch.store import digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8039")
    parser.add_argument("--restart-worker", action="store_true")
    parser.add_argument("--project", default="rolewatch", help="Compose project to restart")
    options = parser.parse_args()

    def request(path, method="GET", body=None):
        with urlopen(Request(options.api + "/api/" + path,
                             data=json.dumps(body).encode() if body is not None else None,
                             method=method, headers={"Content-Type": "application/json"}), timeout=10) as response:
            return json.load(response)

    def until(check):
        for _ in range(80):
            value = check()
            if value:
                return value
            time.sleep(0.5)
        raise TimeoutError("The worker did not finish before the replay deadline")

    def finished(run_id):
        run = next((row for row in request("runs") if row["id"] == run_id), None)
        if run and run["state"] in ("complete", "partial", "error") and not run["pending_assessments"]:
            return run
        return None

    started = time.monotonic()
    first_id = request("runs", "POST", {"kind": "demo"})["id"]
    first = until(lambda: finished(first_id))
    keys = {digest(row["key"])[:24]: row["key"] for row in demo_postings(DEMO_SOURCES[0])}
    jobs = {keys[row["id"]]: row for row in request("jobs?view=all") if row["id"] in keys}
    outcomes = {key: row["outcome"] for key, row in jobs.items()}
    assert outcomes == DEMO_LABELS, (outcomes, DEMO_LABELS)
    assert first["seen"] == len(DEMO_LABELS) and first["new_versions"] == len(DEMO_LABELS), first
    assert first["failed_assessments"] == 0 and first["waiting_for_review"] == 1, first
    review = jobs["ambiguous"]["id"]
    paused = request(f"jobs/{review}")
    assert paused["review_question"]
    if options.restart_worker:
        subprocess.run(["docker", "compose", "-p", options.project, "restart", "worker"],
                       cwd=ROOT, check=True, stdout=sys.stderr)
    try:
        request(f"jobs/{review}/review", "POST", {"decision": "accept", "version": "0" * 64})
        raise AssertionError("A stale review was accepted")
    except HTTPError as exc:
        assert exc.code == 409, exc
    request(f"jobs/{review}/review", "POST", {"decision": "accept", "version": paused["version"],
                                           "note": "Keep visible while Brazil hiring is unconfirmed."})
    accepted = until(lambda: request(f"jobs/{review}") if request(f"jobs/{review}")["outcome"] == "plausible" else None)
    assert accepted["uncertainties"], accepted
    submitted = jobs["agent"]["id"]
    request(f"jobs/{submitted}/application", "PUT", {"status": "Submitted"})
    assert request("jobs?view=applications")[0]["id"] == submitted
    second_id = request("runs", "POST", {"kind": "demo"})["id"]
    repeat = until(lambda: finished(second_id))
    assert repeat["seen"] == first["seen"] and repeat["new_versions"] == 0, repeat
    assert request(f"jobs/{submitted}")["status"] == "Submitted"
    assert len({row["id"] for row in request("jobs?view=all") if row["id"] in keys}) == len(keys)
    assert request(f"jobs/{submitted}/similar")
    print(json.dumps({"labels_matched": len(outcomes), "initial_versions": first["new_versions"],
                      "replay_new_versions": repeat["new_versions"], "paused_reviews": first["waiting_for_review"],
                      "review_resumed_after_restart": options.restart_worker, "application_preserved": True,
                      "fixture_tokens": first["input_tokens"] + first["output_tokens"],
                      "seconds": round(time.monotonic() - started, 2)}, indent=2))


if __name__ == "__main__":
    main()
