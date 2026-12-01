from rolewatch import exa
from rolewatch.discovery import DiscoveryStep, choose_leads, next_search


def test_agent_can_choose_only_fresh_observed_leads():
    rows = [
        {"url": "https://jobs.example.com/a", "state": "candidate"},
        {"url": "https://jobs.example.com/b", "state": "known"},
        {"url": "https://jobs.example.com/c", "state": "candidate"},
    ]
    assert choose_leads(rows, [3, 3, 9, 2, 1], 1) == ["https://jobs.example.com/c"]


def test_repeat_query_is_skipped_even_when_whitespace_and_case_change():
    step = DiscoveryStep(scope="boards", query=" Remote  data jobs ", inspect=[])
    receipts = [{"id": "exa:abc", "query": "remote data jobs", "domains": exa._SEARCH_DOMAINS}]
    assert next_search(step, receipts) is None
    assert next_search(step.model_copy(update={"scope": "web"}), receipts)
