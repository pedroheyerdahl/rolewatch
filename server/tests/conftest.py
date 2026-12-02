import os
from contextlib import contextmanager, nullcontext
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from rolewatch import api, store

pytest_plugins = ("tests.search_fixtures",)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    db_tests = Path(__file__).parent / "db"
    configured = os.getenv("ROLEWATCH_TEST_DB_URL")
    for item in items:
        if item.path.is_relative_to(db_tests):
            item.add_marker(pytest.mark.db)
        if not configured and item.get_closest_marker("db"):
            item.add_marker(pytest.mark.skip(reason="set ROLEWATCH_TEST_DB_URL to a disposable PostgreSQL database"))


@contextmanager
def temporary_database():
    admin_url = os.environ["ROLEWATCH_TEST_DB_URL"]
    database_name = f"rolewatch_test_{uuid4().hex}"
    name = sql.Identifier(database_name)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
        try:
            yield make_conninfo(admin_url, dbname=database_name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(name))


@pytest.fixture
def database_environment(monkeypatch):
    monkeypatch.delenv("ROLEWATCH_AUTH_MODE", raising=False)
    monkeypatch.delenv("ROLEWATCH_ENABLE_SEARCH_AI", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


@pytest.fixture
def disposable_database(database_environment, monkeypatch):
    """Isolate tests that exercise real commits or multiple connections."""
    with temporary_database() as url:
        monkeypatch.setenv("DATABASE_URL", url)
        yield


@pytest.fixture(scope="session")
def rollback_database():
    with temporary_database() as url:
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", url)
            store.initialize()
        yield url


@pytest.fixture
def conn(rollback_database, database_environment, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", rollback_database)
    with store.db() as connection, connection.transaction(force_rollback=True):
        yield connection


@pytest.fixture
def api_client(monkeypatch, conn):
    monkeypatch.setattr(api, "db", lambda: nullcontext(conn))
    # Entering the app lifespan would open a separate pool.
    return TestClient(api.app)


@pytest.fixture
def profile():
    return {"facts": [], "languages": []}


@pytest.fixture
def exa_transport(monkeypatch):
    from types import SimpleNamespace

    from rolewatch import exa_client

    state = SimpleNamespace(requests=[], body=b"", error=None)

    def open_request(request, **kwargs):
        state.requests.append(request)
        if state.error:
            raise state.error
        return nullcontext(SimpleNamespace(read=lambda _limit: state.body))

    monkeypatch.setattr(exa_client.OPENER, "open", open_request)
    return state


@pytest.fixture(scope="session")
def workos_signing_key():
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def token(monkeypatch, workos_signing_key):
    from datetime import datetime, timedelta, timezone

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    issuer = 'https://api.workos.com/user_management/client_test'
    monkeypatch.setenv('ROLEWATCH_AUTH_MODE', 'workos')
    monkeypatch.setenv('WORKOS_ISSUER', issuer)
    monkeypatch.setenv('WORKOS_JWKS_URL', 'https://api.workos.com/test-rolewatch-jwks')
    monkeypatch.setenv('WORKOS_CLIENT_ID', 'client_test')
    public = jwt.algorithms.RSAAlgorithm.to_jwk(workos_signing_key.public_key(), as_dict=True)
    monkeypatch.setattr(jwt.PyJWKClient, 'fetch_data', lambda _: {'keys': [{**public, 'kid': 'rolewatch-test-key'}]})

    def sign(subject='user_alice', email='alice@example.test', *, wrong_signature=False,
             expires_in=timedelta(minutes=5), **changes):
        now = datetime.now(timezone.utc)
        claims = {'iss': issuer, 'client_id': 'client_test', 'sub': subject,
                  'sid': f'session_{subject}', 'auth_time': int(now.timestamp()),
                  'iat': now, 'exp': now + expires_in, 'email': email, 'email_verified': True}
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048) if wrong_signature else workos_signing_key
        encoded = jwt.encode({**claims, **changes}, key, algorithm='RS256', headers={'kid': 'rolewatch-test-key'})
        return {'Authorization': 'Bearer ' + encoded}

    return sign


@pytest.fixture
def pilot_client(disposable_database, token):
    store.migrate_hosted()
    with TestClient(api.app) as client:
        yield client
