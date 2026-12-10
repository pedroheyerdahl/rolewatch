from contextlib import contextmanager

import pytest
from langchain_core.exceptions import ModelRefusalError

from rolewatch import collector, exa_client, index_store, source_discovery, source_http


def _post_capturing(monkeypatch, results=()):
    sent = []

    def post(endpoint, payload, *, step):
        sent.append((endpoint, payload, step))
        return {"results": list(results)}

    monkeypatch.setattr(exa_client, "post", post)
    return sent


@pytest.mark.parametrize("scope, expected", [
    ("ats", {"includeDomains": source_discovery.harvest_domains()}),
    ("web", {"excludeDomains": [*source_discovery.harvest_domains(), *source_discovery.EXCLUDED_DOMAINS],
             "contents": {"extras": {"links": 100}}}),
    ("employer", {"excludeDomains": list(source_discovery.EXCLUDED_DOMAINS),
                  "contents": {"extras": {"links": 100}}}),
])
def test_each_search_scope_sends_its_own_domain_filters(monkeypatch, scope, expected):
    sent = _post_capturing(monkeypatch)
    source_discovery.search("vaga analista", scope, 25)
    (endpoint, payload, step), = sent
    assert (endpoint, step) == ("search", "source_discovery_search")
    assert payload == {"query": "vaga analista", "numResults": 25, "type": "auto", **expected}


def test_a_search_names_the_pages_it_found_and_the_links_they_carry(monkeypatch):
    _post_capturing(monkeypatch, [{"url": "https://acme.example/careers", "extras": {"links": ["https://a.example", 7]}},
                                  {"url": 3}, "junk"])
    pages, links = source_discovery.search("careers", "web", 10)
    assert [page["url"] for page in pages] == ["https://acme.example/careers"]
    assert links == ["https://a.example"]


@contextmanager
def _db():
    yield object()


def _plan(monkeypatch, history, reply):
    monkeypatch.setattr(source_discovery, "db", lambda **_: _db())
    monkeypatch.setattr(index_store, "recent_discovery_searches", lambda *_: history)
    monkeypatch.setattr(index_store, "sources_by_kind", lambda _conn: {})
    monkeypatch.setattr(index_store, "recall_by_country", lambda _conn: {})
    monkeypatch.setattr(source_discovery, "structured_model", lambda *_: None)

    def invoke(_model, _prompt, _payload, *, step):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(source_discovery, "invoke_openai", invoke)


def test_the_plan_drops_a_search_already_run_and_repeats_within_the_plan(monkeypatch):
    plan = source_discovery.SourcePlan(queries=[
        source_discovery.SourceQuery(query="Vaga  Analista", scope="ats"),
        source_discovery.SourceQuery(query="werken bij logistiek", scope="web"),
        source_discovery.SourceQuery(query="Werken bij  logistiek", scope="web")])
    _plan(monkeypatch, [{"query": "vaga analista"}], plan)
    assert source_discovery.plan_queries() == [{"query": "werken bij logistiek", "scope": "web"}]


def test_a_refused_plan_plans_no_searches(monkeypatch):
    _plan(monkeypatch, [], ModelRefusalError("no"))
    assert source_discovery.plan_queries() == []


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
