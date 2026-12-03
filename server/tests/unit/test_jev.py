import json
from urllib.error import HTTPError

import pytest

from rolewatch import jev, worker


def test_shadow_takes_a_bounded_sample_across_the_entire_batch(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_JEV_SHADOW", "1")
    titles = [f"Title {index:03d}" for index in range(128)]
    excluded = set(titles[::2])
    monkeypatch.setattr(worker, "triage_titles", lambda *_: excluded)
    source = {"title_triage": None}
    brief = {"titles": ["Data Engineer"], "skills": [], "avoid": []}

    assert worker.board_title_filter(source, brief)(titles) == excluded
    sample = source["title_triage_sample"]
    decisions = sample["decisions"]
    assert sample["total"] == len(titles)
    assert len(decisions) == 32
    assert all(decisions.keys() & set(titles[start:start + 32]) for start in range(0, 128, 32))
    assert decisions == {title: title in excluded for title in decisions}
    assert sample["brief"] == brief

@pytest.mark.parametrize("failure", [None, "http", "invalid_probability"])
def test_jev_compares_the_saved_sample_in_one_request(monkeypatch, failure):
    brief = {"titles": ["AI Engineer"], "skills": ["LLM agents"], "avoid": ["Sales"]}
    titles = ["Account Executive", "Applied AI Engineer"]
    sample = {"brief": brief, "decisions": {titles[1]: False, titles[0]: True}, "total": 128}
    requests = []

    def respond(request, timeout):
        assert request.full_url == "https://ai-gateway.vercel.sh/v1/evaluate"
        assert request.get_header("Authorization") == "Bearer fixture"
        assert timeout > 0
        payload = json.loads(request.data)
        requests.append(json.loads(payload["state"]))
        assert payload["model"] == "typesafe-ai/jev-1.14.0"
        assert set(payload["questions"]) == {"title_0", "title_1"}
        if failure == "http":
            raise HTTPError(request.full_url, 429, "rate limited", {}, None)
        return json.dumps({"answers": {
            "title_1": {"probability": True if failure else 0.70},
            "title_0": {"probability": 0.69},
        }})

    monkeypatch.setattr(jev, "read_response", respond)
    report = jev.compare_title_triage(sample, "fixture")

    assert requests == [{"search_brief": brief, "titles": {"0": titles[0], "1": titles[1]}}]
    assert (report["titles"], report["sampled"]) == (128, 2)
    if failure:
        assert report["scored"] == 0
        assert report["reason"] == ("rate_limited" if failure == "http" else "validation_error")
    else:
        assert report["scored"] == 2
        assert report["current_only"] == [{"title": "Account Executive", "jev_probability": 0.69}]
        assert report["jev_only"] == [{"title": "Applied AI Engineer", "jev_probability": 0.70}]



def test_jev_posting_replay_uses_structured_evidence_without_the_candidate_profile(monkeypatch):
    facts = {"worksites": [{"value": {"country": "AR"}, "source": "country"}]}
    row = {
        "job_id": "fixture", "location_scope": "eligible",
        "input": {"posting": {"title": "Data Engineer", "company": "Example", "url": "https://example.test/jobs/1",
                              "description": "Attend the Buenos Aires office weekly.", "source_facts": facts,
                              "raw": {"irrelevant": "provider payload"}},
                  "profile": {"criteria": {"residence": "BR"}, "facts": ["private candidate evidence"]}},
    }

    def respond(request, _timeout):
        payload = json.loads(request.data)
        state = json.loads(payload["state"])
        assert state["residence_country"] == "Brazil"
        assert state["posting"]["source_facts"] == facts
        assert "private candidate evidence" not in payload["state"]
        assert "provider payload" not in payload["state"]
        assert list(payload["questions"]) == ["location_conflict"]
        return json.dumps({"answers": {"location_conflict": {"probability": 0.85}}})

    monkeypatch.setattr(jev, "read_response", respond)
    report = jev.compare_posting_locations([row], "fixture")
    assert report["scored"] == 1
    assert report["disagreements"] == [{
        "job_id": "fixture", "title": "Data Engineer", "current_location_scope": "eligible",
        "jev_probability": 0.85, "jev_excluded": True,
    }]
