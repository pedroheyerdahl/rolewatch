import json
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock

import pytest

from rolewatch import index_cascade, paid_usage
from rolewatch.criteria import criteria_from, stage_brief


URL = "https://acme.com/jobs/42"
WORK = {"titles": ["Platform Engineer", "data engineer"], "skills": ["Build data pipelines"], "avoid": ["Support sales"]}


@pytest.fixture
def profile():
    return {
        "criteria": {
            **WORK,
            "avoid_required_duties": ["on-call"], "target_levels": ["senior"],
            "preferred_employers": ["Acme"], "residence": "BR", "authorized": ["CA"],
            "employer_locations": ["CA", "EUROPE"], "employment_types": ["contract"],
            "work_arrangements": ["remote"], "excluded_posting_languages": ["de"],
            "exclude_local_payroll": True, "salary_minimum": 100_000,
            "pay_currency": "USD", "pay_period": "monthly",
        },
    }


@pytest.fixture
def capture_payload():
    class PayloadCaptured(BaseException):
        """Stop at the provider boundary, outside production error handling."""

    def capture(action, step, expected):
        def intercept(provider, actual_step, request, _maximum, _live_call):
            raise PayloadCaptured(provider, actual_step, request["payload"])

        with paid_usage.replay_provider_calls(intercept, providers={"openai", "exa"}), pytest.raises(PayloadCaptured) as captured:
            action()
        assert captured.value.args == ("openai", step, json.dumps(expected, ensure_ascii=False))

    return capture


@pytest.fixture
def stub_db(monkeypatch):
    def stub(module):
        conn = Mock()
        conn.execute.return_value = cursor = MagicMock()
        cursor.fetchall.return_value = []
        cursor.fetchone.return_value = None
        monkeypatch.setattr(module, "db", lambda: nullcontext(conn))
        return cursor

    return stub


def test_title_triage_payload(stub_db, profile, capture_payload):
    stub_db(index_cascade.store)
    brief = stage_brief(criteria_from(profile), "title_triage")
    capture_payload(lambda: index_cascade._triage(["Data Engineer"], brief), "title_triage",
                    {"search_brief": {**WORK, "titles": ["data engineer", "Platform Engineer"]},
                     "titles": {0: "Data Engineer"}})
