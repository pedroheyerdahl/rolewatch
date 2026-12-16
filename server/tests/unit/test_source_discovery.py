import pytest

from rolewatch import collector, exa_client, source_discovery, source_http


def _post_capturing(monkeypatch, results=()):
    sent = []

    def post(endpoint, payload, *, step):
        sent.append((endpoint, payload, step))
        return {"results": list(results)}

    monkeypatch.setattr(exa_client, "post", post)
    return sent


def test_company_lookup_searches_public_careers_pages(monkeypatch):
    sent = _post_capturing(monkeypatch)
    source_discovery.search("Initech careers")
    assert sent == [("search", {"query": "Initech careers", "numResults": 10, "type": "auto",
                                "excludeDomains": list(source_discovery.EXCLUDED_DOMAINS),
                                "contents": {"extras": {"links": 100}}}, "source_discovery_search")]


def test_discovery_without_employers_makes_no_exa_searches(monkeypatch):
    sent = _post_capturing(monkeypatch)
    monkeypatch.setattr(source_discovery, "due_employers", lambda: [])
    assert not source_discovery.discover("discovery-2026-12-08")
    assert sent == []


def test_greenhouse_pay_is_read_from_the_posting_the_search_selected(monkeypatch):
    urls = []

    def fetch_json(url, **_options):
        urls.append(url)
        return {"id": 42, "pay_input_ranges": []}

    monkeypatch.setattr(source_http, "fetch_json", fetch_json)
    source = {"url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs"}
    collector.enrich_greenhouse_pay(source, {"raw": {"id": 42}})
    assert urls == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/42?pay_transparency=true"]
    with pytest.raises(ValueError, match="Invalid Greenhouse posting ID"):
        collector.enrich_greenhouse_pay(source, {"raw": {"id": "x"}})
    monkeypatch.setattr(source_http, "fetch_json", lambda *_a, **_k: {"id": 7})
    with pytest.raises(ValueError, match="Invalid Greenhouse posting detail"):
        collector.enrich_greenhouse_pay(source, {"raw": {"id": 42}})
