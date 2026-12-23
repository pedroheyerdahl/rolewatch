"""Trimmed public payloads saved from live boards, and the collector run over them."""
import json
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

from rolewatch import collector, index_version, job_store, source_http

# Closed openings are absent from the feed, or listed with a status or detail that reports the opening closed.
ATS_FEEDS = json.loads((Path(__file__).parent / "fixtures" / "ats_feeds.json").read_text())


def saved_feed(monkeypatch, case):
    def fetch(url, accept, **_kwargs):
        body = case["responses"][url]
        if body == 404:
            raise HTTPError(url, 404, "Not Found", {}, BytesIO())
        return body.encode() if isinstance(body, str) else json.dumps(body).encode()

    monkeypatch.setattr(source_http, "fetch", fetch)
    return collector.collect({"kind": case["kind"], "url": case["board"], "name": "Employer"})


def card(posting):
    """The work mode and pay a collected posting's card shows."""
    facts = index_version.validate_facts(index_version.read_board_facts(posting["key"].split(":", 1)[0], posting))
    return job_store.card_workplace(facts), job_store.card_pay(posting, facts)
