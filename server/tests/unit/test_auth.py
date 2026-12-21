import subprocess
import sys
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException

from rolewatch import auth, guest_preview, store, worker
from rolewatch.config import daily_ceilings


def test_railway_requires_workos_mode(monkeypatch):
    monkeypatch.delenv("ROLEWATCH_AUTH_MODE", raising=False)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "ci")
    with pytest.raises(RuntimeError, match="ROLEWATCH_AUTH_MODE=workos"):
        auth.local_workspace_id()
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    assert auth.local_workspace_id() is None


@pytest.mark.parametrize(("variables", "message"), [
    ({"INFERENCE_DAILY_USD": "-1"}, "INFERENCE_DAILY_USD"),
    ({"INFERENCE_BACKLOG_USD": "60"}, "INFERENCE_BACKLOG_UNTIL"),
    ({"INFERENCE_BACKLOG_USD": "lots", "INFERENCE_BACKLOG_UNTIL": "2026-12-14"}, "INFERENCE_BACKLOG_USD"),
])
def test_worker_checks_the_inference_ceiling_at_startup(monkeypatch, variables, message):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(worker, "require_database_schema", lambda **_: pytest.fail("Worker opened the database"))

    with pytest.raises(RuntimeError, match=message):
        worker.main()


def test_a_backlog_allowance_raises_both_ceilings_through_its_last_day(monkeypatch):
    monkeypatch.delenv("INFERENCE_DAILY_USD", raising=False)
    monkeypatch.setenv("INFERENCE_BACKLOG_USD", "60")
    monkeypatch.setenv("INFERENCE_BACKLOG_UNTIL", "2026-12-14")

    assert daily_ceilings(date(2026, 12, 14)) == (Decimal(80), Decimal(75))
    assert daily_ceilings(date(2026, 12, 15)) == (Decimal(20), Decimal(15))


def test_a_starting_process_waits_only_for_connection_capacity(monkeypatch):
    connect = Mock(side_effect=[
        psycopg.OperationalError("remaining connection slots are reserved for roles with SUPERUSER"),
        psycopg.OperationalError("sorry, too many clients already"),
        "connection",
        psycopg.OperationalError("password authentication failed"),
    ])
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(store, "sleep", lambda _: None)
    assert store.connect() == "connection"
    with pytest.raises(psycopg.OperationalError, match="password"):
        store.connect()


def test_pools_fit_the_database_connection_limit():
    # Two API instances, one worker pool, and both workers' slot sessions during rollout. The slot session also holds
    # the worker's owner lock.
    api_connections = store.API_POOL_SIZE + guest_preview.POOL_SIZE
    pool = worker.worker_pool_size(worker.background_jobs(None, "admin", send_emails=True))
    assert 2 * api_connections + pool + 2 < 97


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
sys.modules['rolewatch.evals'] = None
import rolewatch.store
assert 'rolewatch.collector' not in sys.modules
assert 'openai' not in sys.modules
import rolewatch.worker
assert 'fastapi' not in sys.modules
import rolewatch.api
"""], check=True)
