import pytest
from langchain_core.exceptions import ModelRefusalError
from langchain_core.messages import AIMessage

from rolewatch import index_harvest, paid_usage, site_publisher
from tests.unit.test_public_boards import CAREERS_SITEMAP

SITE = {"kind": "jsonld", "url": "https://werkenbij.vanderzee.nl", "name": "werkenbij.vanderzee.nl"}


@pytest.fixture
def replies(monkeypatch):
    """Answer the site_publisher step from a list, and keep what it was asked."""
    asked, answers = [], []

    def invoke(_model, _prompt, payload, *, step):
        asked.append((step, payload))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return site_publisher.SitePublisher(reason="", publisher=answer)

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(site_publisher, "structured_model", lambda *_args: None)
    monkeypatch.setattr(site_publisher, "invoke_openai", invoke)
    return answers, asked


@pytest.mark.parametrize(("answer", "aggregator", "name"), [
    ("job_board", True, "werkenbij.vanderzee.nl"),
    ("employer", False, "Van der Zee Logistiek"),
    ("staffing_agency", False, "Van der Zee Logistiek"),
    ("unclear", False, "Van der Zee Logistiek"),
    (ModelRefusalError(raw_message=AIMessage(content="")), False, "Van der Zee Logistiek"),
])
def test_a_site_that_puts_one_name_on_every_posting_is_read_once_before_it_is_registered(
        jsonld_site, replies, answer, aggregator, name):
    answers, asked = replies
    answers.append(answer)
    board = dict(SITE)
    assert index_harvest._read_outcome(board) == "validated"
    assert board["sources"] == [{"kind": "jsonld", "url": CAREERS_SITEMAP, "name": name, "aggregator": aggregator}]
    (step, payload), = asked
    assert step == "site_publisher" and payload["domain"] == "werkenbij.vanderzee.nl"
    assert {row["employer"] for row in payload["postings"]} == {"Van der Zee Logistiek"}


def test_a_site_already_judged_or_naming_many_employers_needs_no_paid_read(jsonld_site, replies):
    known = {**SITE, "site_aggregator": True}
    assert index_harvest._read_outcome(known) == "validated" and known["sources"][0]["aggregator"]
    many = {**SITE, "url": "https://dewolffwerkt.nl", "name": "dewolffwerkt.nl"}
    assert index_harvest._read_outcome(many) == "validated" and many["sources"][0]["aggregator"]
    assert replies[1] == []


def test_a_spent_ceiling_stops_the_run_and_a_failed_call_is_tried_again(jsonld_site, replies):
    from datetime import date

    answers, _ = replies
    answers.extend([paid_usage.PaidUsageLimit("spent", date(2026, 12, 23)), RuntimeError("provider down")])
    with pytest.raises(paid_usage.PaidUsageLimit):
        index_harvest._read_outcome(dict(SITE))
    assert index_harvest._read_outcome(dict(SITE)) == "failed"
