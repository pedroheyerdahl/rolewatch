import subprocess
import sys
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from rolewatch import api, auth, worker
from rolewatch.config import validate_pilot_limits


def test_railway_requires_workos_mode(monkeypatch):
    monkeypatch.delenv("ROLEWATCH_AUTH_MODE", raising=False)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "ci")
    with pytest.raises(RuntimeError, match="ROLEWATCH_AUTH_MODE=workos"):
        auth.local_workspace_id()
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    assert auth.local_workspace_id() is None


def test_onboarding_country_catalog_is_public_but_search_preferences_are_private(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    client = TestClient(api.app)
    assert client.get("/api/countries").json()["countries"]["BR"] == "Brazil"
    assert client.get("/api/criteria").status_code == 401


def test_open_signup_preview_cannot_claim_results_anonymously(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "false")
    client = TestClient(api.app)
    assert client.post("/api/onboarding/search", json={}).status_code == 422
    assert client.put("/api/onboarding/search/00000000-0000-0000-0000-000000000001").status_code == 401
    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "true")
    assert client.post("/api/onboarding/search", json={}).status_code == 401


@pytest.mark.parametrize(("invite_only", "cap", "missing_limit"), [
    ("", "", "OPENAI"),
    ("false", "", "EXA"),
    ("true", "2", "EXA"),
])
def test_workos_worker_checks_signup_limits_at_startup(monkeypatch, invite_only, cap, missing_limit):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", invite_only)
    monkeypatch.setenv("ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES", cap)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setenv("ROLEWATCH_OPENAI_DAILY_CALL_LIMIT", "100")
    monkeypatch.setenv("ROLEWATCH_EXA_DAILY_CALL_LIMIT", "100")
    variable = f"ROLEWATCH_{missing_limit}_DAILY_CALL_LIMIT"
    monkeypatch.delenv(variable)
    monkeypatch.setattr(worker, "require_database_schema", lambda **_: pytest.fail("Worker opened the database"))

    with pytest.raises(RuntimeError, match="both OpenAI and Exa"):
        worker.main()

    monkeypatch.setenv(variable, "100")
    validate_pilot_limits()


@pytest.fixture
def workspace_lookup(monkeypatch):
    lookup = Mock(side_effect=AssertionError('Unexpected workspace lookup'))
    monkeypatch.setattr(auth, 'workspace_id_for_subject', lookup)
    monkeypatch.setattr(auth, 'provision_workspace', Mock(side_effect=AssertionError('Unexpected workspace provisioning')))
    return lookup


@pytest.mark.parametrize('claims', [
    {'client_id': 'client_other', 'aud': 'rolewatch-api'},
    {'client_id': None},
    {'iss': 'https://other.example'},
    {'wrong_signature': True},
    {'sub_type': 'agent'},
    {'expires_in': timedelta(minutes=-2)},
], ids=['wrong-client', 'no-client', 'wrong-issuer', 'wrong-signature', 'agent', 'expired'])
def test_invalid_auth_token_is_rejected_before_database_access(token, claims, workspace_lookup):
    with pytest.raises(HTTPException) as error:
        auth._resolve_token(token(**claims)['Authorization'])
    assert error.value.status_code == 401


def test_valid_auth_token_resolves_existing_workspace(token, workspace_lookup):
    workspace_id = uuid4()
    workspace_lookup.configure_mock(side_effect=None, return_value=workspace_id)

    assert auth._resolve_token(token()['Authorization']) == (workspace_id, 'user_alice', 'alice@example.test', False)
    workspace_lookup.assert_called_once_with('user_alice')


def test_store_and_background_import_boundaries():
    subprocess.run([sys.executable, "-c", """
import sys
import rolewatch.store
assert 'rolewatch.collector' not in sys.modules
assert 'rolewatch.web_postings' not in sys.modules
assert 'openai' not in sys.modules
import rolewatch.jev
assert 'fastapi' not in sys.modules
import rolewatch.worker
assert 'fastapi' not in sys.modules
"""], check=True)
