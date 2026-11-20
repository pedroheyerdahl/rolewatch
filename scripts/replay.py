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
from urllib.parse import urlencode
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
        run = next((row for row in request("runs?workspace=demo") if row["id"] == run_id), None)
        if run and run["phase"] in ("ready", "partial", "error") and not run["pending_assessments"]:
            return run
        return None

    started = time.monotonic()
    real_before = request("summary")
    first_id = request("runs", "POST", {"kind": "demo"})["id"]
    first = until(lambda: finished(first_id))
    keys = {digest(row["key"])[:24]: row["key"] for row in demo_postings(DEMO_SOURCES[0])}
    jobs = {keys[row["id"]]: row for row in request("jobs?view=all&workspace=demo") if row["id"] in keys}
    outcomes = {key: row["outcome"] for key, row in jobs.items()}
    assert outcomes == DEMO_LABELS, (outcomes, DEMO_LABELS)
    assert first["seen"] == len(DEMO_LABELS) and first["new_versions"] == len(DEMO_LABELS), first
    assert first["failed_assessments"] == 0 and first["waiting_for_review"] == 1, first
    review = jobs["ambiguous"]["id"]
    totals = request("summary?workspace=demo")
    matches = request("jobs?view=matches&workspace=demo")
    needs_review = request("jobs?view=review&workspace=demo")
    assert len(matches) == totals["matches"] == 5
    assert request("jobs?view=inbox&workspace=demo") == matches
    assert request("jobs?view=tracked&workspace=demo") == matches
    assert [row["id"] for row in needs_review] == [review] and totals["needs_review"] == 1
    assert review not in {row["id"] for row in matches}
    browse = request("jobs/browse?workspace=demo&limit=1")
    assert len(browse["jobs"]) == 1
    assert browse["total"] == len(matches) + len(needs_review)
    next_page = request("jobs/browse?workspace=demo&limit=1&offset=1")
    assert len(next_page["jobs"]) == 1 and next_page["jobs"][0]["id"] != browse["jobs"][0]["id"]
    assert next_page["total"] == browse["total"] and next_page["facets"] == browse["facets"]
    assert browse["jobs"][0]["found_at"] and not browse["jobs"][0]["posted_at"]
    assert request("jobs/browse?workspace=demo&days=7&limit=1") == browse
    assert {r["value"]: r["count"] for r in browse["facets"]["title"]}[jobs["agent"]["title"]] == 2
    assert {r["value"]: r["count"] for r in browse["facets"]["place"]}[jobs["agent"]["location"]] == 2
    review_filters = {"workspace": "demo", "status": "Needs review", "title": jobs["ambiguous"]["title"],
                      "place": jobs["ambiguous"]["location"]}
    narrowed = request("jobs/browse?" + urlencode(review_filters))
    assert [row["id"] for row in narrowed["jobs"]] == [review]
    assert narrowed["total"] == 1
    assert sum(option["count"] for option in narrowed["facets"]["title"]) == 1
    narrowed = request("jobs/browse?" + urlencode({**review_filters, "status": "Not applied yet"}))
    assert narrowed["jobs"] == []
    paused = request(f"jobs/{review}?workspace=demo")
    assert paused["review_question"]
    if options.restart_worker:
        subprocess.run(["docker", "compose", "-p", options.project, "restart", "worker"],
                       cwd=ROOT, check=True, stdout=sys.stderr)
    try:
        request(f"jobs/{review}/review?workspace=demo", "POST", {"decision": "accept", "version": "0" * 64})
        raise AssertionError("A stale review was accepted")
    except HTTPError as exc:
        assert exc.code == 409, exc
    request(f"jobs/{review}/review?workspace=demo", "POST", {"decision": "accept", "version": paused["version"],
                                           "note": "Keep visible while Brazil hiring is unconfirmed."})
    def accepted_review():
        job = request(f"jobs/{review}?workspace=demo")
        return job if job["outcome"] == "plausible" else None

    accepted = until(accepted_review)
    assert accepted["uncertainties"], accepted
    submitted = jobs["agent"]["id"]
    request(f"jobs/{submitted}/application?workspace=demo", "PUT", {"status": "Submitted"})
    tracked = request("jobs?view=applications&workspace=demo")[0]
    assert tracked["id"] == submitted and tracked["status_changed_at"]
    skipped = jobs["data"]["id"]
    request(f"jobs/{skipped}/application?workspace=demo", "PUT", {"status": "Decided not to apply"})
    assert {row["id"] for row in request("jobs?view=applications&workspace=demo")} == {submitted, skipped}
    assert [row["id"] for row in request("jobs?view=applied&workspace=demo")] == [submitted]
    assert [row["id"] for row in request("jobs?view=skipped&workspace=demo")] == [skipped]
    assert [row["id"] for row in request("jobs?view=applied&status=Submitted&workspace=demo")] == [submitted]
    base_filters = {"view": "visible", "workspace": "demo", "screening": "matches",
                    "status": ["Submitted", "Decided not to apply"]}
    both = request("jobs?" + urlencode(base_filters, doseq=True))
    assert {row["id"] for row in both} == {submitted, skipped}
    narrowed = {**base_filters, "q": jobs["agent"]["title"], "location": jobs["agent"]["location"]}
    assert [row["id"] for row in request("jobs?" + urlencode(narrowed, doseq=True))] == [submitted]
    assert request("jobs?" + urlencode({**narrowed, "location": "Nowhere fixture"}, doseq=True)) == []
    assert request("jobs?view=applied&status=Interviewing&workspace=demo") == []
    tracked_ids = {row["id"] for row in request("jobs?view=tracked&workspace=demo")}
    remaining_matches = {row["id"] for row in request("jobs?view=matches&workspace=demo")}
    assert tracked_ids == remaining_matches | {submitted, skipped}
    assert request("summary?workspace=demo")["applications"] == 1
    assert request("summary?workspace=demo")["skipped"] == 1
    request(f"jobs/{submitted}/application?workspace=demo", "PUT", {
        "next_action": "Follow up", "follow_up_on": "2030-04-22",
    })
    tracked_again = request(f"jobs/{submitted}?workspace=demo")
    assert tracked_again["status_changed_at"] == tracked["status_changed_at"]
    assert (tracked_again["next_action"], tracked_again["follow_up_on"]) == ("Follow up", "2030-04-22")
    second_id = request("runs", "POST", {"kind": "demo"})["id"]
    repeat = until(lambda: finished(second_id))
    assert repeat["seen"] == first["seen"] and repeat["new_versions"] == 0, repeat
    assert request(f"jobs/{submitted}?workspace=demo")["status"] == "Submitted"
    assert len({row["id"] for row in request("jobs?view=all&workspace=demo") if row["id"] in keys}) == len(keys)
    assert request("summary") == real_before
    assert not any(row["id"] in keys for row in request("jobs?view=all"))
    assert not any(row["kind"] == "demo" for row in request("runs"))
    print(json.dumps({"labels_matched": len(outcomes), "initial_versions": first["new_versions"],
                      "replay_new_versions": repeat["new_versions"], "paused_reviews": first["waiting_for_review"],
                      "review_resumed_after_restart": options.restart_worker, "application_preserved": True,
                      "fixture_tokens": first["input_tokens"] + first["output_tokens"],
                      "seconds": round(time.monotonic() - started, 2)}, indent=2))


if __name__ == "__main__":
    main()
