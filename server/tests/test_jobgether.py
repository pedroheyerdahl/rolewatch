from urllib.parse import parse_qs, urlsplit

from rolewatch import collector, jobgether
from rolewatch.criteria import criteria_from


def test_search_keeps_page_one_matches_when_the_next_page_fails(monkeypatch):
    offer = {"title": "Staff Data Engineer", "company": "Example Co",
             "url": "https://jobgether.com/offer/example", "location": "France"}
    queries = []

    def fetch(url, **_options):
        query = parse_qs(urlsplit(url).query)
        queries.append(query)
        if query["page"] == ["2"]:
            raise TimeoutError("timed out")
        return {"jobs": [offer, {**offer, "url": "https://other.net/offer/example"},
                         {**offer, "title": "Finance Researcher"}],
                "pagination": {"hasMore": True}}

    monkeypatch.setattr(collector, "_fetch_json", fetch)
    brief = criteria_from({"criteria": {"titles": ["Staff Data Engineer", "Senior Data Engineer"],
                                        "residence": "FR"}})
    offers, errors = jobgether.candidates(brief)
    assert offers == [{k: offer[k] for k in ("title", "company", "url")}]
    assert errors == ["Data Engineer / france: timed out"]
    assert [(q["keyword"], q["locations"], q["page"]) for q in queries] == [
        (["Data Engineer"], ["france"], ["1"]), (["Data Engineer"], ["france"], ["2"]),
    ]
