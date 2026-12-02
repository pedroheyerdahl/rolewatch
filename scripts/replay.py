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

from rolewatch.demo import DEMO_LABELS, DEMO_SOURCES, demo_postings
from rolewatch.store import posting_id

ROOT = Path(__file__).resolve().parents[1]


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

    def browse(**filters):
        return request("jobs/browse?" + urlencode({"workspace": "demo", **filters}, doseq=True))

    def facets(**filters):
        return request("jobs/metadata?" + urlencode({"workspace": "demo", **filters}, doseq=True))["facets"]

    def detail(job_id):
        return request(f"jobs/{job_id}?workspace=demo")

    started = time.monotonic()
    real_before = request("jobs/browse")["total"]
    first_id = request("runs", "POST", {"kind": "demo"})["id"]
    first = until(lambda: finished(first_id))
    ids = {row["key"]: posting_id(row) for row in demo_postings(DEMO_SOURCES[0])}
    outcomes = {key: detail(job_id)["outcome"] for key, job_id in ids.items()}
    assert outcomes == DEMO_LABELS, (outcomes, DEMO_LABELS)
    assert first["new_versions"] == len(DEMO_LABELS) and first["matches"] == 5, first
    assert first["failed_assessments"] == 0 and first["waiting_for_review"] == 1, first
    review = ids["ambiguous"]
    agent = detail(ids["agent"])

    # The inbox shows matches and open reviews, and hides exclusions.
    listed = browse()
    assert listed["total"] == 6 and review in {row["id"] for row in listed["jobs"]}
    page = browse(limit=1)
    next_page = browse(limit=1, offset=1)
    assert len(page["jobs"]) == 1 and next_page["jobs"][0]["id"] != page["jobs"][0]["id"]
    assert next_page["total"] == page["total"] == 6
    assert page["jobs"][0]["found_at"] and not page["jobs"][0]["posted_at"]
    assert browse(days=7, limit=1) == page
    inbox_facets = facets()
    assert {r["value"]: r["count"] for r in inbox_facets["title"]}[agent["title"]] == 2
    assert agent["location"] == "Remote anywhere"
    assert {r["value"]: r["count"] for r in inbox_facets["place"]}["Remote anywhere"] == 3
    paused = detail(review)
    assert paused["review_question"]
    review_filters = {"status": "Needs review", "title": paused["title"], "place": paused["location"]}
    narrowed = browse(**review_filters)
    assert [row["id"] for row in narrowed["jobs"]] == [review] and narrowed["total"] == 1
    assert sum(option["count"] for option in facets(**review_filters)["title"]) == 1
    assert browse(**{**review_filters, "status": "Not applied yet"})["jobs"] == []

    if options.restart_worker:
        subprocess.run(["docker", "compose", "-p", options.project, "restart", "worker"],
                       cwd=ROOT, check=True, stdout=sys.stderr)

    def rejected(code, path, method, body):
        try:
            request(path, method, body)
        except HTTPError as exc:
            return exc.code == code
        return False

    assert rejected(409, f"jobs/{review}/review?workspace=demo", "POST", {"decision": "accept", "version": "0" * 64})
    assert rejected(404, "jobs/missing/application?workspace=demo", "PUT", {"status": "Submitted"})
    assert rejected(404, f"jobs/{review}/application", "PUT", {"status": "Submitted"})
    request(f"jobs/{review}/review?workspace=demo", "POST", {"decision": "accept", "version": paused["version"],
                                           "note": "Keep visible while Brazil hiring is unconfirmed."})
    accepted = until(lambda: (job := detail(review))["outcome"] == "plausible" and job)
    assert accepted["uncertainties"] and not accepted["review_question"], accepted

    submitted, skipped = ids["agent"], ids["data"]
    request(f"jobs/{submitted}/application?workspace=demo", "PUT", {"status": "Submitted"})
    tracked = detail(submitted)
    assert tracked["status"] == "Submitted" and tracked["status_changed_at"]
    request(f"jobs/{skipped}/application?workspace=demo", "PUT", {"status": "Decided not to apply"})
    assert [row["id"] for row in browse(status="Submitted")["jobs"]] == [submitted]
    assert [row["id"] for row in browse(status="Decided not to apply")["jobs"]] == [skipped]
    assert {row["id"] for row in browse(status=["Submitted", "Decided not to apply"])["jobs"]} == {submitted, skipped}
    assert browse(status="Interviewing")["jobs"] == []
    assert browse()["total"] == 6
    request(f"jobs/{submitted}/application?workspace=demo", "PUT", {"status": "Submitted"})
    assert detail(submitted)["status_changed_at"] == tracked["status_changed_at"]

    second_id = request("runs", "POST", {"kind": "demo"})["id"]
    repeat = until(lambda: finished(second_id))
    assert repeat["new_versions"] == 0, repeat
    assert detail(submitted)["status"] == "Submitted"
    assert request("jobs/browse")["total"] == real_before
    assert rejected(404, f"jobs/{submitted}", "GET", None)
    assert not any(row["kind"] == "demo" for row in request("runs"))
    print(json.dumps({"labels_matched": len(outcomes), "initial_versions": first["new_versions"],
                      "replay_new_versions": repeat["new_versions"], "paused_reviews": first["waiting_for_review"],
                      "review_resumed_after_restart": options.restart_worker, "application_preserved": True,
                      "seconds": round(time.monotonic() - started, 2)}, indent=2))


if __name__ == "__main__":
    main()
