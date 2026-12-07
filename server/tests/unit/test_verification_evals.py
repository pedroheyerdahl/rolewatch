"""Test the verification scorecards without paid providers."""
import json
from argparse import Namespace
from pathlib import Path

import pytest

from rolewatch.evals.recordings import Recorder
from rolewatch.evals.targets import page_reader, preferred_selection, verification_build
from rolewatch.paid_usage import replay_provider_calls
from rolewatch.web_postings import LivePage, PageRedirect, WebFindings


def test_page_reader_panel_replays_a_grounded_opening():
    panel = Path(__file__).parents[1] / "fixtures" / "page_reader_eval.json"
    case = next(row for row in page_reader.cases(Namespace(dataset=panel)) if row["id"] == "direct-opening")
    original = case["expected"]["opening"]
    index = original["publisher"] + "careers"
    case["input"]["pages"]["https://example.org/"] = {"url": original["publisher"]}
    replies = iter([
        ([original["url"]], {"openings": []}),
        ([original["url"], original["publisher"]], {"openings": [], "follow": [{"page": 1, "link": 0}]}),
        ([original["url"], original["publisher"], index], {"openings": [{
            "page": 0, "title": "Data Engineer", "employer": "Atlas Labs",
            "duty": "Build data pipelines for rainfall measurements.",
            "apply": "Apply now", "application_link": 0, "location": "Remote in Brazil.",
            "publisher_page": 1, "publisher_quote": "Atlas Labs develops open source environmental data tools.",
            "career_path": [{"page": 1, "link": 0}, {"page": 2, "link": 0}],
        }]}),
    ])

    def replay(provider, step, request, _maximum, _live_call):
        assert (provider, step) == ("openai", "page_reader")
        urls, parsed = next(replies)
        assert [page["url"] for page in json.loads(request["payload"])["pages"]] == urls
        return {"parsed": parsed, "raw": None, "parsing_error": None, "raw_parsed_model": False, "raised": False}

    with replay_provider_calls(replay, providers=("openai",)):
        result = page_reader.score(case, page_reader.run(case))
    assert result["openings"] == [original]
    assert result["missed_originals"] == result["false_verified_openings"] == 0


def test_reader_scores_only_confirmed_references(tmp_path):
    dataset = tmp_path / "cases.json"
    Recorder.save(dataset, {"version": "test", "requires_review": True, "cases": [
        {"id": "seen"}, {"id": "waiting"},
    ]})
    Recorder.save(tmp_path / "review.json", [
        {"id": "seen", "expected": {"closure": "https://example.org/opening"}, "confirmed": True},
        {"id": "waiting", "expected": {}, "confirmed": False},
    ])
    row, = page_reader.cases(Namespace(dataset=dataset))
    assert row["id"] == "seen"
    assert row["expected"] == {"closure": "https://example.org/opening"}
    assert row["panel"]["confirmed_references"] == 1
    assert row["panel"]["unconfirmed_references"] == 1


def test_page_reader_counts_a_wrong_closure_once_across_aliases():
    original = "https://example.org/opening"
    alias = "https://example.org/alias"
    expected = {"opening": {"url": original, "title": "Data Engineer", "employer": "Atlas",
                           "publisher": "https://example.org/"}}
    result = WebFindings(closures={original: "Position filled", alias: "Position filled"}, redirects={alias: original})
    row = page_reader.score({"expected": expected}, result)
    assert row["missed_originals"] == 1
    assert row["wrong_closures"] == 1
    assert row["false_verified_openings"] == 0


def test_page_reader_compares_closure_aliases_with_the_same_destination():
    alias = "https://example.org/old"
    redirect = "https://example.org/redirect"
    canonical = "https://example.org/current"
    result = WebFindings(closures={canonical: "Position filled"}, redirects={alias: redirect, redirect: canonical})
    assert page_reader.score({"expected": {"closure": alias}}, result)["wrong_closures"] == 0


@pytest.mark.parametrize(("observed_id", "missed"), [("123", 0), ("456", 1)])
@pytest.mark.parametrize("is_closed", [False, True])
def test_page_reader_scores_the_ats_handoff_to_the_exact_requisition(is_closed, observed_id, missed):
    url = "https://boards.greenhouse.io/atlas/jobs/123"
    expected = {"closure": url} if is_closed else {"opening": {
        "url": url, "title": "Data Engineer", "employer": "Atlas", "publisher": "https://example.org/",
    }}
    found = WebFindings(boards={f"https://job-boards.greenhouse.io/atlas/jobs/{observed_id}"})
    row = page_reader.score({"expected": expected}, found)
    assert row["missed_originals"] == row["wrong_closures"] == 0
    assert row["missed_ats_handoffs"] == missed
    summary = page_reader.summary([row | {"cost_usd": 0, "calls": []}])
    assert summary["primary_errors"] == missed


def test_preferred_shortlist_scores_readable_references_only():
    case = {"expected": {"1": "verified", "2": "verified", "3": "not an opening",
                         "4": "unknown", "5": "unknown"}}
    row = preferred_selection.score(case, [2, 3, 4])
    summary = preferred_selection.summary([row | {"cost_usd": 0.012, "calls": [{"step": "preferred_selection"}]}])
    assert summary["primary_errors"] == summary["secondary_errors"] == 1
    assert summary["verified_selected"] == 1
    assert summary["unknown_in_pool"] == 2
    assert summary["unknown_selected"] == 1
    assert summary["selection_requests_per_verified_opening"] == 1
    assert summary["usd_per_verified_opening"] == 0.012


def test_preferred_reference_distinguishes_fetch_failures_from_negative_pages():
    closed = "https://example.org/closed"
    index = "https://boards.greenhouse.io/atlas"
    redirect = "https://example.org/redirect"
    unreadable = "https://example.org/unreadable"
    ats = "https://boards.greenhouse.io/atlas/jobs/123"
    pages = {closed: None, index: LivePage(index, "Our careers page", "Careers"),
             redirect: PageRedirect(ats), ats: LivePage(ats, "Build pipelines", "Data Engineer")}
    findings = WebFindings(boards={ats}, redirects={redirect: ats})
    reference = verification_build.preferred_reference
    assert reference(closed, "Atlas", pages, findings) == "not an opening"
    assert reference(index, "Atlas", pages, findings) == "not an opening"
    assert reference(redirect, "Atlas", pages, findings) == "unknown"
    assert reference(ats, "Atlas", pages, findings) == "unknown"
    assert reference(unreadable, "Atlas", pages, findings) == "unknown"


def test_preferred_reference_leaves_readable_unverified_requisition_unknown():
    url = "https://reposts.example.org/atlas"
    destination = "https://atlas.example.com/careers/data-engineer"
    pages = {url: PageRedirect(destination),
             destination: LivePage(destination, "Atlas. Build data pipelines.", "Data Engineer")}
    findings = WebFindings(redirects={url: destination})
    assert verification_build.preferred_reference(url, "Atlas", pages, findings) == "unknown"
    findings.postings[destination] = {"company": "Different employer"}
    assert verification_build.preferred_reference(url, "Atlas", pages, findings) == "not an opening"


def test_preferred_ats_references_use_the_exact_native_requisition(monkeypatch):
    root = "https://boards.greenhouse.io/atlas/jobs/"
    urls = [root + req for req in ("123", "456", "789")]

    def collect(checks, _collector):
        (board, _options), = checks
        key = verification_build.posting_key(board["kind"], board["url"], "123")
        yield board, 0, [{"key": key, "company": "Atlas"}], None

    monkeypatch.setattr(verification_build, "collect_boards", collect)
    assert verification_build.preferred_ats_references(urls, "Atlas") == {
        urls[0]: "verified", urls[1]: "not an opening", urls[2]: "not an opening",
    }
