"""Score the openings a generated extractor reads from a frozen employer site."""
import json
from pathlib import Path
from urllib.error import HTTPError

from ... import extracted
from ...store import digest
from ..scorecard import completed

DEFAULT_DATASET = "tests/fixtures/extractor_writer_eval.json"
HAS_IMPACT_GATE = False  # The no-extractor baseline reads zero openings at these sites.


def cases(args):
    panel = json.loads((args.dataset or Path(DEFAULT_DATASET)).read_text(encoding="utf-8"))
    meta = {"version": panel["version"], "digest": digest(panel)}
    for case in panel["cases"]:
        yield {**case, "panel": meta, "steps": ("extractor_writer",), "providers": ("openai",)}


def run(case):
    data = case["input"]
    pages = data["pages"]

    class SavedSite:
        root = data["root"]

        def read(self, url):
            content = pages.get(url, {}).get("body")
            if content is None:
                raise HTTPError(url, 404, "Absent from the saved site", None, None)
            return extracted.PageSample(url=url, body=content)

    try:
        _, postings = extracted.generate(SavedSite(), {
            "name": data["employer"], "sample_urls": [data["sample_url"]], "spec": None,
        }, {}, {})
    except extracted.NeedsRendering as error:
        return {"decision": "needs_rendering", "reason": str(error), "openings": []}
    except (extracted.Drift, extracted.Unavailable, HTTPError) as error:
        return {"decision": "rejected", "reason": str(error), "openings": []}
    return {"decision": "accepted", "openings": sorted([post["url"], post["title"]] for post in postings)}


def score(case, result):
    expected = {job["url"]: job["title"] for job in case["expected"]["openings"]}
    opened = dict(result["openings"])
    return {**result, "missed": [[url, expected[url]] for url in sorted(expected.keys() - opened)],
            "non_openings": [[url, opened[url]] for url in sorted(opened.keys() - expected)],
            "reference_openings": len(expected)}


def summary(rows):
    scored = [row for row in rows if completed(row)]
    references = sum(row["reference_openings"] for row in scored)
    return {"primary_errors": sum(len(row["missed"]) for row in scored), "primary_denominator": references,
            "secondary_errors": sum(len(row["non_openings"]) for row in scored),
            "secondary_denominator": sum(len(row["openings"]) for row in scored),
            "no_extractor_baseline_misses": references, "sites_accepted": sum(row["decision"] == "accepted" for row in scored),
            "sites_scored": len(scored), "openings": sum(len(row["openings"]) for row in scored)}


def markdown_details(report, amount, _whole):
    quality = report["quality"]
    cost = report["cost"]["usd"]
    accepted = quality["sites_accepted"]
    return ["", f"Sites accepted: {accepted}/{quality['sites_scored']}",
            f"Openings extracted: {quality['openings']}",
            f"Misses with no extractor: {quality['no_extractor_baseline_misses']}",
            f"Average cost per accepted site: {amount(cost / accepted) if accepted and cost is not None else 'unavailable'}"]
