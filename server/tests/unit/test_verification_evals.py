"""Test the verification scorecards without paid providers."""
from argparse import Namespace
from contextlib import nullcontext
from decimal import Decimal

import pytest
from psycopg.conninfo import conninfo_to_dict

from rolewatch.evals import __main__ as cli
from rolewatch.evals import recordings
from rolewatch.evals.recordings import Recorder
from rolewatch.evals.targets import page_reader, preferred_selection, _verification_build as verification_build
from rolewatch.web_postings import LivePage, PageRedirect, WebFindings


def test_reader_scores_only_confirmed_references(tmp_path):
    dataset = tmp_path / "cases.json"
    recordings.write_json(dataset, {"version": "test", "requires_review": True, "cases": [
        {"id": "seen"}, {"id": "waiting"},
    ]})
    recordings.write_json(tmp_path / "review.json", [
        {"id": "seen", "expected": {"closure": "https://example.org/opening"}, "confirmed": True},
        {"id": "waiting", "expected": {}, "confirmed": False},
    ])
    row, = page_reader.cases(Namespace(dataset=dataset))
    assert row["id"] == "seen"
    assert row["expected"] == {"closure": "https://example.org/opening"}
    assert row["panel"]["confirmed_references"] == 1
    assert row["panel"]["unconfirmed_references"] == 1


@pytest.fixture
def private_build_args(tmp_path, monkeypatch):
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://127.0.0.1/fixture")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setattr(verification_build.store, "replay_workspace_id", lambda workspace: workspace)
    monkeypatch.setattr(verification_build.store, "connection_pool", lambda **_: nullcontext())
    return Namespace(build=tmp_path / "dataset", cache=tmp_path / "cache",
                     max_usd=Decimal(0), max_calls=None, workspace=None)


def test_private_build_and_cli_cannot_write_to_the_same_cache(private_build_args, capsys):
    args = private_build_args
    build_dataset = verification_build.build_dataset
    panel = args.build.parent / "panel.json"
    recordings.write_json(panel, {"version": "test", "cases": [
        {"id": "example", "group": "example", "split": "development", "input": {"results": []}, "expected": {}},
    ]})

    def capture(_workspace):
        with pytest.raises(SystemExit, match="2"):
            cli.main(["preferred_selection", "--dataset", str(panel), "--cache", str(args.cache),
                      "--max-usd", "0"])
        assert "already being written" in capsys.readouterr().err
        return {"cases": [], "review": [{"id": "fixture"}]}, {}

    result = build_dataset("page_reader", args, capture)
    assert (args.build / "cases.json").is_file()
    assert (args.build / "review.json").is_file()
    assert set(result) == {"dataset", "review"}
    with pytest.raises(SystemExit, match="2"):
        cli.main(["preferred_selection", "--dataset", str(panel), "--cache", str(args.build),
                  "--max-usd", "0"])
    assert "dataset directory" in capsys.readouterr().err
    with pytest.raises(ValueError, match="already exists"):
        build_dataset("page_reader", args, lambda _: pytest.fail("Existing dataset recaptured"))


def test_failed_dataset_publish_leaves_destination_available_for_retry(private_build_args, monkeypatch):
    args = private_build_args
    build_dataset = verification_build.build_dataset
    save = verification_build.write_json

    def capture(_workspace):
        return {"cases": [], "review": [{"id": "fixture"}]}, {}

    def interrupt(path, *values, **options):
        if path.name == "cases.json":
            assert path.with_name("review.json").is_file()
            raise OSError("failed to write cases")
        return save(path, *values, **options)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(verification_build, "write_json", interrupt)
        with pytest.raises(OSError, match="failed to write cases"):
            build_dataset("page_reader", args, capture)
    assert not (args.build / "review.json").exists()
    build_dataset("page_reader", args, capture)
    assert (args.build / "cases.json").is_file()


@pytest.mark.parametrize("inside_cache", [False, True])
def test_private_publish_refuses_a_destination_claimed_by_a_cache_writer(private_build_args, monkeypatch, inside_cache):
    args = private_build_args
    metadata = recordings.recording_metadata
    writer = args.build
    if inside_cache:
        args.build = writer / "page_reader"

    def check_destination(directory):
        if directory != writer:
            return metadata(directory)
        assert not any(directory.iterdir())
        with pytest.raises(ValueError, match="already being written"):
            verification_build.build_dataset("page_reader", args, lambda _: pytest.fail("Capture started"))
        return {}

    monkeypatch.setattr(recordings, "recording_metadata", check_destination)
    with Recorder("cache", writer).capture(("openai",)):
        assert (writer / "recording.json").is_file()
        assert not (args.build / "cases.json").exists()


def test_private_build_rejects_per_case_recording_as_its_replay_cache(private_build_args):
    args = private_build_args
    manifest = args.cache / "recording.json"
    recordings.write_json(manifest, {"shared_replies": False})
    original = manifest.read_bytes()
    with pytest.raises(ValueError, match="per-case recording"):
        verification_build.build_dataset("page_reader", args, lambda _: pytest.fail("Capture started"))
    assert manifest.read_bytes() == original


def test_private_dataset_and_cache_must_use_separate_paths(private_build_args):
    args = private_build_args
    args.build = args.cache / "page_reader"
    with pytest.raises(ValueError, match="cache outside"):
        verification_build.build_dataset("page_reader", args, lambda _: pytest.fail("Capture started"))


def test_private_build_pins_the_default_connection_address(private_build_args, monkeypatch):
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    addresses = []

    def connections(**kwargs):
        addresses.append(conninfo_to_dict(kwargs["conninfo"])["hostaddr"])
        return nullcontext()

    monkeypatch.setattr(verification_build.store, "connection_pool", connections)
    verification_build.build_dataset("page_reader", private_build_args, lambda _: ({"cases": []}, {}))
    assert addresses == ["127.0.0.1"]


@pytest.mark.parametrize("is_closed", [False, True], ids=["wrong-closure", "expected-closure"])
def test_page_reader_scores_closures_once_across_redirects(is_closed):
    alias = "https://example.org/old"
    redirect = "https://example.org/redirect"
    canonical = "https://example.org/current"
    expected = {"closure": alias} if is_closed else {"opening": {
        "url": canonical, "title": "Data Engineer", "employer": "Atlas", "publisher": "https://example.org/",
    }}
    findings = WebFindings(closures=dict.fromkeys((canonical, alias), "Position filled"),
                          redirects={alias: redirect, redirect: canonical})
    row = page_reader.score({"expected": expected}, findings)
    assert row["missed_originals"] == row["wrong_closures"] == int(not is_closed)
    assert row["false_verified_openings"] == 0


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


@pytest.mark.parametrize(("board_slug", "actual_company", "reference"), [
    ("atlas", "atlas", "verified"),
    ("atlaslabs", "atlaslabs", "unknown"),
    ("atlaslabs", "Atlas", "verified"),
    ("atlaslabs", "Different employer", "not an opening"),
])
def test_preferred_ats_references_use_the_exact_native_requisition(monkeypatch, board_slug, actual_company, reference):
    root = f"https://boards.greenhouse.io/{board_slug}/jobs/"
    urls = [root + req for req in ("123", "456")]

    def collect(checks, _collector):
        (board, _options), = checks
        yield board, 0, [{"key": "native-id", "raw": {"id": "different-id"},
                          "url": urls[0], "company": actual_company}], None

    monkeypatch.setattr(verification_build, "collect_boards", collect)
    assert verification_build.preferred_ats_references(urls, "Atlas") == {
        urls[0]: reference, urls[1]: "not an opening",
    }
