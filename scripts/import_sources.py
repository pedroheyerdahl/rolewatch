#!/usr/bin/env python3
"""Import configured public employer boards from a source JSON file."""
import argparse
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--api", default="http://127.0.0.1:8039")
    args = parser.parse_args()
    data = json.loads(args.file.read_text())
    entries = data["feeds"] if isinstance(data, dict) else data
    processed = skipped = 0
    failures = []
    for row in entries:
        if row.get("kind") not in ("ashby", "greenhouse", "lever", "workable", "workday", "breezy", "smartrecruiters",
                                   "teamtailor", "strider", "codelitt", "agileengine", "howdy"):
            skipped += 1
            continue
        source = {"name": row.get("company") or row["name"], "kind": row["kind"], "url": row["url"]}
        request = Request(args.api + "/api/sources", data=json.dumps(source).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=10):
                processed += 1
        except HTTPError as exc:
            failures.append({"name": row["name"], "status": exc.code, "reason": exc.read(500).decode()})
    print(json.dumps({"imported_or_updated": processed, "unsupported": skipped, "failures": failures}, indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
