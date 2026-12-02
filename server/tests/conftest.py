import os
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from rolewatch import api, baseline, store

pytest_plugins = ("tests.search_fixtures",)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    db_tests = Path(__file__).parent / "db"
    for item in items:
        if item.path.is_relative_to(db_tests):
            item.add_marker(pytest.mark.db)


@pytest.fixture(autouse=True)
def require_db(request):
    if request.node.get_closest_marker("db") and not os.getenv("ROLEWATCH_TEST_DB_URL"):
        pytest.skip("set ROLEWATCH_TEST_DB_URL to a disposable pgvector database")


@pytest.fixture
def disposable_database(monkeypatch):
    monkeypatch.delenv("ROLEWATCH_AUTH_MODE", raising=False)
    monkeypatch.setenv("ROLEWATCH_SEARCH_TIMES", "08:00,19:00")
    admin_url = os.environ["ROLEWATCH_TEST_DB_URL"]
    database_name = f"rolewatch_test_{uuid4().hex}"
    name = sql.Identifier(database_name)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
        try:
            monkeypatch.setenv("DATABASE_URL", make_conninfo(admin_url, dbname=database_name))
            yield
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(name))


@pytest.fixture
def test_database(disposable_database):
    store.initialize()


@pytest.fixture
def conn(test_database):
    with store.db() as connection:
        try:
            yield connection
        finally:
            connection.rollback()


@pytest.fixture
def api_client(monkeypatch, conn):
    for module in (api, baseline):
        monkeypatch.setattr(module, "db", lambda: nullcontext(conn))
    # test_database has initialized the schema. The app lifespan would start a separate pool.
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
def token(monkeypatch, disposable_database, workos_signing_key):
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
def pilot_client(token):
    with TestClient(api.app) as client:
        yield client
