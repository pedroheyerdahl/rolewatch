"""Judge a daily Workday dataset file before it feeds the index.

    python -m rolewatch.evals workday_feed --dataset data/evals/workday-feed/<panel>

A panel pins dated files by hash, a fixed set of Workday references, and checked drops. A reference counts only
when a file saw the posting within its found-time window. The target makes no provider call.
"""
import argparse
import json
import shutil
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime
from functools import cache
from pathlib import Path

from ...boards import ats_lead, posting_key, url_identity_key, workday
from ...boards.common import opening_path, url_parts
from ...content_hash import digest
from ...index_coverage import FOUND_WINDOW
from ...workday_feed import file_rows, file_sha256, row_site
from ..recordings import write_json
from ..scorecard import completed

HAS_IMPACT_GATE = False
CHECK_OUTCOMES = ("closed", "live", "moved", "unreachable")


def _keys(url, requisition=None):
    """The keys a Workday posting is known by: its requisition on its tenant, and its URL ID as the URL writes it."""
    lead = ats_lead(url)
    if not lead or lead[0]["kind"] != "workday":
        return set()
    parts = url_parts(url)
    requisition = requisition or workday.ADAPTER.url_requisition(parts, opening_path(parts))
    keys = {url_identity_key(url)}
    if requisition:
        keys.add(posting_key("workday", lead[0]["url"], requisition.lower()))
    return keys - {None}


@cache
def load(directory):
    """Each pinned file's rows by key, its sites, and its posting keys, checked against the panel's hashes."""
    directory = Path(directory)
    panel = json.loads((directory / "panel.json").read_text(encoding="utf-8"))
    found_times = sorted(datetime.fromisoformat(ref["found_at"]) for ref in panel["references"])
    overlaps = False
    files = []
    for pinned in sorted(panel["files"], key=lambda file: file["published"]):
        path = directory / pinned["path"]
        if file_sha256(path) != pinned["sha256"]:
            raise ValueError(f"{path} does not match its pinned hash.")
        by_key, sites, postings = defaultdict(list), defaultdict(set), set()
        for rows in file_rows(path, ("url", "requisition_id", "fetched_at", "description")):
            for row in rows:
                if (site := row_site(row)) is None:
                    continue
                board, requisition, seen = site
                if not overlaps and found_times:
                    first = bisect_left(found_times, seen - FOUND_WINDOW)
                    overlaps = first < len(found_times) and found_times[first] <= seen + FOUND_WINDOW
                key = posting_key("workday", board["url"], requisition.lower())
                sites[board["url"]].add(key)
                postings.add(key)
                sighting = {"seen": seen, "described": bool((row.get("description") or "").strip())}
                for found_by in _keys(row["url"], requisition):
                    by_key[found_by].append(sighting)
        files.append({"published": pinned["published"], "sha256": pinned["sha256"], "by_key": by_key,
                      "sites": sites, "postings": postings})
    if not found_times:
        raise ValueError("Workday coverage is unavailable without pinned references.")
    return panel, files, overlaps


def cases(args):
    if args.dataset is None or not (args.dataset / "panel.json").is_file():
        raise ValueError("workday_feed requires --dataset: a panel directory with panel.json.")
    directory = str(args.dataset.resolve())
    panel, files, _ = load(directory)
    pins = {"files": [{key: file[key] for key in ("published", "sha256")} for file in files],
            "references": panel["references"], "checked_drops": panel.get("checked_drops", [])}
    pins = {"version": files[-1]["published"] if files else None, "digest": digest(pins)}
    for ref in panel["references"]:
        yield {"id": digest(ref["url"])[:16], "group": ref["employer"].casefold(), "split": "test",
               "panel": pins, "input": {**ref, "directory": directory}, "expected": {}, "steps": (), "providers": ()}


def run(case):
    ref = case["input"]
    found_at = datetime.fromisoformat(ref["found_at"])
    keys = _keys(ref["url"])
    _, files, overlaps = load(ref["directory"])
    if not overlaps:
        return {"member": None}
    for file in files:
        sightings = [sighting for key in keys for sighting in file["by_key"].get(key, ())
                     if abs(sighting["seen"] - found_at) <= FOUND_WINDOW]
        if sightings:
            return {"member": True, "file": file["published"],
                    "described": any(sighting["described"] for sighting in sightings)}
    listed = any(file["by_key"].get(key) for file in files for key in keys)
    return {"member": False, "reason": "outside_window" if listed else "not_listed"}


def score(case, output):
    lead = ats_lead(case["input"]["url"])
    return {**output, "directory": case["input"]["directory"], "board": lead[0]["url"] if lead else None}


def churn(files):
    """Postings added and dropped between consecutive files, the drops split by whether their site stayed listed."""
    pairs = []
    for before, after in zip(files, files[1:]):
        dropped = before["postings"] - after["postings"]
        kept_sites = {key for url, keys in before["sites"].items() if url in after["sites"] for key in keys}
        pairs.append({"from": before["published"], "to": after["published"],
                      "added": len(after["postings"] - before["postings"]), "dropped": len(dropped),
                      "dropped_on_listed_sites": len(dropped & kept_sites)})
    return pairs


def checked_drops(panel, files):
    """The drop candidates our reads checked, by outcome, and how many the pinned files really dropped."""
    dropped = set().union(*(before["postings"] - after["postings"] for before, after in zip(files, files[1:])))
    checks = panel.get("checked_drops", ())
    unknown = sorted({check["outcome"] for check in checks} - set(CHECK_OUTCOMES))
    if unknown:
        raise ValueError(f"Unknown check outcomes {unknown}; use {', '.join(CHECK_OUTCOMES)}.")
    return {"checked": len(checks), "by_outcome": dict(Counter(check["outcome"] for check in checks)),
            "dropped_in_files": sum(bool(_keys(check["url"]) & dropped) for check in checks)}


def summary(rows):
    valid = [row for row in rows if completed(row)]
    members = [row for row in valid if row["member"]]
    boards = {row["board"] for row in valid}
    directories = {row["directory"] for row in valid}
    panel, files, overlaps = load(next(iter(directories))) if len(directories) == 1 else ({}, [], False)
    covered = {url for file in files for url in file["sites"]}
    return {"primary_errors": len(valid) - len(members) if overlaps else None, "secondary_errors": 0,
            "primary_denominator": len(valid) if overlaps else 0, "secondary_denominator": 0,
            "membership": {"found": len(members), "references": len(valid),
                           "outside_window": sum(row.get("reason") == "outside_window" for row in valid)}
            if overlaps else None,
            "described": {"rows": sum(row["described"] for row in members), "members": len(members)},
            "boards": {"references": len(boards), "covered": len(boards & covered),
                       "per_file": {file["published"]: len(file["sites"]) for file in files}},
            "churn": churn(files), "checked_drops": checked_drops(panel, files) if files else None}


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    member, boards = quality["membership"], quality["boards"]
    lines = [""]
    if member is None:
        lines.append("Membership unavailable. No file observation overlaps a reference window.")
    else:
        lines.extend([f"In a file within the found-time window: {member['found']}/{member['references']} "
                      f"({member['outside_window']} only outside it)",
                      f"With a description: {quality['described']['rows']}/{quality['described']['members']}"])
    lines.extend([f"Reference boards covered: {boards['covered']}/{boards['references']}",
             "", "| From | To | Added | Dropped | Dropped on listed sites |", "| --- | --- | ---: | ---: | ---: |"])
    lines.extend(f"| {pair['from']} | {pair['to']} | {pair['added']} | {pair['dropped']} | "
                 f"{pair['dropped_on_listed_sites']} |" for pair in quality["churn"])
    if checks := quality["checked_drops"]:
        outcomes = ", ".join(f"{outcome} {count}" for outcome, count in sorted(checks["by_outcome"].items()))
        lines.extend(["", f"Checked drops: {checks['checked']} ({outcomes}); {checks['dropped_in_files']} dropped "
                          "between the pinned files"])
    return lines


def pin(directory, files, references, checked=None):
    if not references:
        raise ValueError("Workday coverage is unavailable without pinned references.")
    directory.mkdir(parents=True)
    manifest = directory / "panel.json"
    try:
        pinned = []
        for published, path in sorted(files.items()):
            target = directory / f"{published}.parquet"
            shutil.copyfile(path, target)
            pinned.append({"published": published, "path": target.name, "sha256": file_sha256(target)})
        panel = {"files": pinned, "references": references,
                 "checked_drops": json.loads(checked.read_text(encoding="utf-8")) if checked else []}
        write_json(manifest, panel)
    except BaseException:
        if not manifest.exists():
            shutil.rmtree(directory)
        raise
    return {"files": pinned, "references": len(references), "checked_drops": len(panel["checked_drops"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pin dated Workday files against a fixed reference panel.")
    parser.add_argument("--pin", type=Path, required=True, metavar="NEW_DIR", help="Create a new panel directory.")
    parser.add_argument("files", nargs="+", metavar="DATE=PATH", help="A file and the date it was published.")
    parser.add_argument("--references-from", type=Path, required=True, help="Panel JSON with pinned Workday references.")
    parser.add_argument("--checked", type=Path, help='JSON list of {"url", "outcome"} drop checks.')
    args = parser.parse_args(argv)
    try:
        files = {}
        for name in args.files:
            published, _, path = name.partition("=")
            files[date.fromisoformat(published).isoformat()] = Path(path)
        references = json.loads(args.references_from.read_text(encoding="utf-8")).get("references")
        print(json.dumps(pin(args.pin, files, references, args.checked), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
