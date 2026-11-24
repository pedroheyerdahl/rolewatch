from urllib.parse import parse_qs, urlsplit

import pytest

from rolewatch import collector
from rolewatch.exa import ats_lead


def source(url):
    board, req = ats_lead(url)
    return board, collector.posting_key(board["kind"], board["url"], req)


def test_workday_sweeps_every_page_and_checks_exact_links_without_listing(monkeypatch):
    path = "/Careers/job/NY/Agent-Engineer_JR1234"
    public = "https://test.wd3.myworkdayjobs.com" + path
    board, key = source(public)
    calls = []

    def fetch(url, payload=None):
        calls.append((url, payload))
        if payload is not None:
            if payload["searchText"] != "Brazil":
                return {"total": 0, "jobPostings": []}
            req = "JR1234" if payload["offset"] == 0 else "JR5678"
            return {"total": 2, "jobPostings": [{"externalPath": "/job/NY/Agent-Engineer_" + req}]}
        return {"jobPostingInfo": {"jobReqId": url.rsplit("_", 1)[-1], "title": "Agent Engineer",
                "location": "Hybrid, United States", "additionalLocations": ["Remote, Brazil"], "canApply": True,
                "jobDescription": "<p>Own production agent orchestration.</p>", "startDate": "2026-11-20"}}

    monkeypatch.setattr(collector, "_fetch_json", fetch)
    postings = collector.collect(board)
    assert {posting["key"].rsplit(":", 1)[-1] for posting in postings} == {"jr1234", "jr5678"}
    assert next(posting for posting in postings if posting["key"] == key)["location_scope"] == "brazil"
    calls.clear()
    opening, = collector.collect(board, exact_urls=[public])
    assert opening["key"] == key and opening["description"] == "Own production agent orchestration."
    assert opening["location"] == "Hybrid, United States | Remote, Brazil"
    assert opening["location_evidence"] == "Remote, Brazil"
    assert len(calls) == 1 and calls[0][1] is None and opening["url"] == public


def test_breezy_reads_employer_description_and_resolves_all_remote_locations(monkeypatch):
    public = "https://sample.breezy.hr/p/c4035bc588f101-data-ml-engineer"
    board, key = source(public)
    rows = [{"id": "c4035bc588f101", "friendly_id": "c4035bc588f101-data-ml-engineer",
             "company": {"name": "Sample"}, "name": "Data / ML Engineer",
             "locations": [{"name": "United States", "is_remote": False},
                           {"name": "Brazil", "is_remote": True}]}]
    monkeypatch.setattr(collector, "_fetch_json", lambda _: rows)
    monkeypatch.setattr(collector, "_fetch", lambda *_: b'<p>Unrelated</p><div class="description">'
                        b'<h2>Requirements</h2><div><p>Build production pipelines.</p></div></div><p>Footer</p>')
    opening, = collector.collect(board, exact_urls=[public])
    assert opening["key"] == key
    assert opening["description"] == "Requirements\nBuild production pipelines."
    assert opening["location"] == "United States | Brazil" and opening["location_scope"] == "brazil"
    assert opening["location_evidence"] == "Brazil | Remote"


def test_smartrecruiters_fetches_full_ad_and_hybrid_overrides_remote(monkeypatch):
    public = "https://jobs.smartrecruiters.com/Sample/744000000000001-staff-data"
    board, key = source(public)

    def fetch(url):
        if "?" in url:
            args = parse_qs(urlsplit(url).query)
            content = [{"id": "744000000000001"}] if args.get("country") == ["br"] else []
            return {"totalFound": len(content), "content": content}
        assert url == board["url"] + "/744000000000001"
        return {"id": "744000000000001", "name": "Staff Data Engineer", "postingUrl": public,
                "location": {"fullLocation": "São Paulo, Brazil", "hybrid": True, "remote": True},
                "jobAd": {"sections": {
                    "jobDescription": {"title": "Responsibilities", "text": "<p>Own data architecture.</p>"},
                    "qualifications": {"title": "Qualifications", "text": "<p>Production data platforms.</p>"}}}}

    monkeypatch.setattr(collector, "_fetch_json", fetch)
    opening, = collector.collect(board)
    assert opening["key"] == key and opening["location_scope"] == "excluded"
    assert "Own data architecture." in opening["description"] and "Production data platforms." in opening["description"]


def test_incomplete_listing_is_an_error():
    with pytest.raises(ValueError, match="pagination"):
        list(collector._pages(lambda _: {"content": [{"id": 1}], "total": 2}, "content", "total", lambda row: row["id"]))


def test_public_detail_adapters_preserve_remote_brazil_exceptions(monkeypatch):
    workday, _ = source("https://test.wd3.myworkdayjobs.com/Careers/job/NY/Engineer_JR1234")
    monkeypatch.setattr(collector, "_fetch_json", lambda url, payload=None: {
        "jobPostingInfo": {"jobReqId": "JR1234", "title": "Engineer", "location": "Remote worldwide", "additionalLocations": ["LATAM excluding Brazil"],
                           "jobDescription": "Build systems.", "canApply": True}})
    opening, = collector.collect(workday, exact_urls=["https://test.wd3.myworkdayjobs.com/Careers/job/NY/Engineer_JR1234"])
    assert opening["location_scope"] == "excluded"

    breezy, _ = source("https://sample.breezy.hr/p/c4035bc588f101-engineer")
    monkeypatch.setattr(collector, "_fetch_json", lambda _: [{"id": "c4035bc588f101", "friendly_id": "c4035bc588f101-engineer",
        "name": "Engineer", "locations": [{"name": "Remote worldwide except Brazil", "is_remote": True}]}])
    monkeypatch.setattr(collector, "_fetch", lambda *_: b'<div class="description">Build systems.</div>')
    opening, = collector.collect(breezy)
    assert opening["location_scope"] == "excluded"


@pytest.mark.parametrize(("place", "country", "extra", "remote_type", "scope"), [
    ("Warsaw, Poland", "PL", [], None, "excluded"),
    ("India, Bengaluru", "IN", [], None, "excluded"),
    ("California - San Francisco", "US", [], None, "excluded"),
    ("Liverpool Office Hub", "GB", [], "Partially Remote", "excluded"),
    ("Warsaw", "PL", ["Remote, Brazil"], "Hybrid", "brazil"),
    ("São Paulo", "BR", [], "Partially Remote", "excluded"),
    ("Remote", None, [], None, "unknown"),
])
def test_workday_country_and_remote_options_reach_screening(monkeypatch, place, country, extra, remote_type, scope):
    from rolewatch.graph import facts_gate

    url = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1234"
    board, _ = source(url)
    monkeypatch.setattr(collector, "_fetch_json", lambda _: {"jobPostingInfo": {
        "jobReqId": "JR1234", "title": "Engineer", "jobDescription": "Build systems.", "location": place,
        "jobRequisitionLocation": {"country": {"alpha2Code": country}}, "remoteType": remote_type,
        "additionalLocations": extra}})
    opening, = collector.collect(board, exact_urls=[url])
    assert opening["location_scope"] == scope
    decision = facts_gate(opening, {"criteria": {"residence": "BR"}, "languages": []})
    assert (decision["outcome"] if decision else None) == ("excluded" if scope == "excluded" else None)
