"""Test the verification scorecards without paid providers."""
from argparse import Namespace
from pathlib import Path

from rolewatch.evals.recordings import Recorder
from rolewatch.evals.targets import page_reader, preferred_selection, verification_build
from rolewatch.paid_usage import replay_provider_calls
from rolewatch.web_postings import LivePage, PageRedirect, WebFindings


def test_page_reader_panel_restores_saved_links_for_the_production_reader():
    panel = Path(__file__).parents[1] / "fixtures" / "page_reader_eval.json"
    reply = {"parsed": {"openings": []}, "raw": None, "parsing_error": None,
             "raw_parsed_model": False, "raised": False}
    with replay_provider_calls(lambda *_: reply, providers=("openai",)):
        for case in page_reader.cases(Namespace(dataset=panel)):
            assert page_reader.run(case).reader_error is None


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
    index = "https://example.org/careers"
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


def test_preferred_reference_uses_the_fetched_redirect_destination():
    url = "https://reposts.example.org/atlas"
    destination = "https://atlas.example.com/careers"
    pages = {url: PageRedirect(destination), destination: LivePage(destination, "Sign up for alerts", "Careers")}
    findings = WebFindings(redirects={url: destination})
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
