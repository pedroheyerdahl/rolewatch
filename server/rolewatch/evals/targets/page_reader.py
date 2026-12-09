"""Replay the production reader against frozen public pages."""
import json
import sys
from pathlib import Path
from statistics import mean

from ... import web_postings
from ...boards import ats_lead
from ...store import digest
from ...telemetry import failure_reason
from ..scorecard import completed, total

DEFAULT_DATASET = "tests/fixtures/page_reader_eval.json"


def read_pages(pages):
    def restore(page):
        if page is None:
            return None
        if "text" in page:
            return web_postings.LivePage(page["url"], page["text"], page["title"],
                                         tuple(tuple(link) for link in page.get("links", ())))
        return web_postings.PageRedirect(**page)

    return {url: restore(page) for url, page in pages.items()}


def reviewed_cases(path, rows):
    review = json.loads(path.with_name("review.json").read_text(encoding="utf-8"))
    references = {row["id"]: row for row in review}
    if len(references) != len(review) or set(references) != {row["id"] for row in rows}:
        raise ValueError("Page reader review must contain exactly one reference for each saved case.")
    confirmed = []
    for row in rows:
        label = references[row["id"]]
        if label["confirmed"] is not True:
            continue
        expected = label["expected"]
        if not valid_reference(expected):
            raise ValueError(f"Invalid page reader reference for {row['id']}.")
        confirmed.append({**row, "expected": expected})
    return confirmed


def valid_reference(expected):
    if expected == {}:
        return True
    if not isinstance(expected, dict):
        return False
    if expected.keys() == {"closure"}:
        return isinstance(expected["closure"], str) and bool(expected["closure"])
    if expected.keys() == {"opening"} and isinstance(posting := expected["opening"], dict):
        return (posting.keys() == {"url", "title", "employer", "publisher"}
                and all(isinstance(value, str) and value for value in posting.values()))
    return False


def cases(args):
    path = args.dataset or Path(__file__).resolve().parents[3] / DEFAULT_DATASET
    data = json.loads(path.read_text(encoding="utf-8"))
    private = data.get("requires_review", False)
    rows = reviewed_cases(path, data["cases"]) if private else data["cases"]
    if private and len(rows) != len(data["cases"]):
        print(f"Page reader: {len(rows)} confirmed, {len(data['cases']) - len(rows)} awaiting review.", file=sys.stderr)
    if not rows:
        raise ValueError("No confirmed page-reader references to score.")
    panel = {"version": data["version"], "digest": digest(rows)}
    if private:
        panel["confirmed_references"] = len(rows)
        panel["unconfirmed_references"] = len(data["cases"]) - len(rows)
    for row in rows:
        yield {**row, "panel": panel, "steps": ("page_reader",), "providers": ("openai",)}


def run(case):
    if not web_postings.model_configured():
        raise ValueError("Configure the capped OpenAI evaluation key or use --replay.")
    payload = case["input"]
    pages = read_pages(payload["pages"])
    url = payload["lead"]["url"]

    def fetch(urls):
        return {target: pages[target] for target in urls if target in pages}

    return web_postings.verify_pages(fetch([url]), fetch=fetch, brief=payload["brief"],
                                     evidence=payload.get("evidence", ()))


def opening(posting):
    return {"url": posting["url"], "title": posting["title"], "employer": posting["company"],
            "publisher": posting["raw"]["publisher"]["homepage"]}


def score(case, findings):
    if findings.reader_error is not None:
        return {"status": "unavailable", "error": failure_reason(findings.reader_error)}

    def resolve(url):
        return web_postings._redirect_target(url, findings.redirects) or url

    postings = [opening(posting) for _, posting in sorted(findings.postings.items())]
    closures = {resolve(url) for url in findings.closures}
    expected = case["expected"]
    original, closed = expected.get("opening"), expected.get("closure")
    reference_url = original["url"] if original else closed
    native = ats_lead(reference_url) if reference_url else None
    web_original = original if not native else None
    row = {"openings": postings, "closures": sorted(closures), "ats_handoffs": sorted(findings.boards),
           "missed_originals": int(web_original is not None and web_original not in postings),
           "wrong_closures": len(closures - {resolve(closed)}),
           "false_verified_openings": sum(posting != web_original for posting in postings),
           "verified_openings": int(web_original is not None and web_original in postings)}
    if native:
        row["missed_ats_handoffs"] = int(not any(ats_lead(url) == native for url in findings.boards))
    return row


def summary(rows):
    valid = [row for row in rows if completed(row)]
    counts = {field: sum(row[field] for row in valid) for field in
              ("missed_originals", "wrong_closures", "false_verified_openings", "verified_openings")}
    dollars = total(row["cost_usd"] for row in rows)
    turns = [sum(call["step"] == "page_reader" for call in row["calls"]) for row in rows]
    verified = counts["verified_openings"]
    missed_handoffs = sum(row.get("missed_ats_handoffs", 0) for row in valid)
    return {**counts, "confirmed_references": len(rows), "missed_ats_handoffs": missed_handoffs,
            "expected_ats_handoffs": sum("missed_ats_handoffs" in row for row in valid),
            "primary_errors": counts["missed_originals"] + counts["wrong_closures"] + missed_handoffs,
            "secondary_errors": counts["false_verified_openings"],
            "primary_denominator": len(valid), "secondary_denominator": len(valid),
            "reader_turns": sum(turns), "mean_turns": mean(turns) if turns else None,
            "usd_per_verified_opening": dollars / verified if dollars is not None and verified else None}


if __name__ == "__main__":
    from ._verification_build import build_main, page_reader_dataset

    build_main("page_reader", page_reader_dataset, default_max_usd="1.25")


def markdown_details(report, amount, _whole):
    quality = report["quality"]
    lines = []
    pending = (report.get("panel") or {}).get("unconfirmed_references", 0)
    lines.extend(["", f"Confirmed references {quality['confirmed_references']} · awaiting review {pending}",
                  f"Missed originals {quality['missed_originals']} · wrong closures {quality['wrong_closures']} · "
                  f"false verified openings {quality['false_verified_openings']}",
                  f"Reader turns {quality['reader_turns']} · "
                  f"cost per verified opening {amount(quality['usd_per_verified_opening'])}"])
    if quality.get("expected_ats_handoffs"):
        lines.append(f"Missed ATS handoffs {quality['missed_ats_handoffs']}/{quality['expected_ats_handoffs']}")
    return lines
