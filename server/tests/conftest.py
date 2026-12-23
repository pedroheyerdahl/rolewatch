import json
import os
from contextlib import contextmanager, nullcontext, suppress
from functools import cache
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from rolewatch import (api, api_admin, api_jobs, api_matching, api_profile, index_harvest, index_match, index_sources,
                       migrations, paid_usage, screening_runs, site_publisher, source_http, store)
from rolewatch.config import LOCAL_WORKSPACE_ID
from datetime import UTC

pytest_plugins = ("tests.index_fixtures", "tests.search_fixtures")
JSONLD_SITES = json.loads((Path(__file__).parent / "fixtures" / "jsonld_sites.json").read_text())


@pytest.fixture
def jsonld_site(monkeypatch):
    """Serve the saved JobPosting sites. An integer is an HTTP error status, a pair a redirect to a location, and an
    exception a failed request."""
    site = SimpleNamespace(pages={**JSONLD_SITES["careers"], **JSONLD_SITES["aggregator"]}, reads=[])

    def fetch(url, _accept, **_options):
        site.reads.append(url)
        body = site.pages[url]
        if isinstance(body, Exception):
            raise body
        if isinstance(body, int):
            raise HTTPError(url, body, "Error", {}, None)
        if isinstance(body, (list, tuple)):
            raise HTTPError(url, body[0], "Redirect", {"Location": body[1]}, None)
        return body.encode()

    monkeypatch.setattr(source_http, "fetch", fetch)
    # A site that names one employer is asked about once, when a model is configured.
    monkeypatch.setattr(site_publisher, "invoke_openai",
                        lambda *_args, **_options: site_publisher.SitePublisher(reason="", publisher="employer"))
    return site


@pytest.fixture(autouse=True)
def no_worker_harvest(monkeypatch):
    """A started worker would query the Common Crawl index server."""
    monkeypatch.setattr(index_harvest, "harvest_newest", lambda newest: None)


@pytest.fixture(autouse=True)
def no_crawled_feeds(monkeypatch):
    """A crawl would read the public employment-service feeds over the network. A feed test registers its feed."""
    monkeypatch.setattr(index_sources, "register_feeds", lambda conn: None)


@pytest.fixture
def saves_queue_no_search(monkeypatch):
    """For tests of what a preferences save rescreens. tests/db/test_refresh_matching.py covers the search a save
    also queues."""
    monkeypatch.setattr(screening_runs, "queue_match", lambda conn, **_: None)


@pytest.fixture(autouse=True)
def no_search_index_build(monkeypatch):
    """The indexes build on a connection of their own, so only tests with a disposable database build them."""
    monkeypatch.setattr(index_match, "ensure_search_indexes", lambda: [])


@pytest.fixture
def record_provider_replies():
    @contextmanager
    def recording():
        replies = {}

        def key(provider, step, request):
            return provider, step, json.dumps(request, sort_keys=True)

        def record(provider, step, request, maximum, live_call):
            reply = json.loads(json.dumps(live_call(), allow_nan=False))
            replies[key(provider, step, request)] = maximum, reply
            return reply

        def replay(provider, step, request, _maximum, _live_call):
            return replies[key(provider, step, request)][1]

        token = paid_usage.provider_observer.set(record)
        try:
            yield replies, replay
        finally:
            paid_usage.provider_observer.reset(token)

    return recording


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    db_tests = Path(__file__).parent / "db"
    configured = os.getenv("ROLEWATCH_TEST_DB_URL")
    for item in items:
        if item.path.is_relative_to(db_tests):
            item.add_marker(pytest.mark.db)
        if not configured and item.get_closest_marker("db"):
            item.add_marker(pytest.mark.skip(reason="set ROLEWATCH_TEST_DB_URL to a disposable PostgreSQL database"))


# Tests connect as production does: a login that owns the schema but is neither superuser nor BYPASSRLS.
APP_LOGIN = "rolewatch_test_app"
# One lock for everything a run creates once in the cluster: the roles and the migrated templates.
CLUSTER_LOCK = "SELECT pg_advisory_lock(hashtext('rolewatch_test_cluster'))"


def pytest_configure(config):
    # Parallel workers inherit the name, so one run migrates once and every test database is a copy.
    if not hasattr(config, "workerinput"):
        os.environ["ROLEWATCH_TEST_TEMPLATE"] = f"rolewatch_template_{uuid4().hex}"


def pytest_sessionfinish(session):
    if os.getenv("ROLEWATCH_TEST_DB_URL") and not hasattr(session.config, "workerinput"):
        # A run that never reached PostgreSQL has no templates to drop.
        with suppress(psycopg.OperationalError), psycopg.connect(os.environ["ROLEWATCH_TEST_DB_URL"],
                                                                 autocommit=True) as admin:
            for local in (False, True):
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(template_name(local))))


@cache
def cluster_roles():
    """Create the cluster-wide roles once, before any database. The baseline grants the workspace role to the login
    running it, which needs the admin option, as a restore does (OPERATIONS.md)."""
    with psycopg.connect(os.environ["ROLEWATCH_TEST_DB_URL"], autocommit=True) as admin:
        admin.execute(CLUSTER_LOCK)
        admin.execute(sql.SQL("""
            DO $$ BEGIN
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname={login}) THEN
                    CREATE ROLE {role} LOGIN PASSWORD {login};
                END IF;
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='rolewatch_workspace') THEN
                    CREATE ROLE rolewatch_workspace NOLOGIN;
                END IF;
            END $$;
            GRANT rolewatch_workspace TO {role} WITH ADMIN TRUE, INHERIT FALSE, SET TRUE;
        """).format(login=sql.Literal(APP_LOGIN), role=sql.Identifier(APP_LOGIN)))


def create_database(admin, database_name, template="template1"):
    """A database the app login owns, and the login's connection to it."""
    admin_url = os.environ["ROLEWATCH_TEST_DB_URL"]
    admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {} OWNER {}").format(
        sql.Identifier(database_name), sql.Identifier(template), sql.Identifier(APP_LOGIN)))
    # pgvector is not a trusted extension, so the administrator installs it, as on production.
    with psycopg.connect(make_conninfo(admin_url, dbname=database_name), autocommit=True) as database:
        database.execute("CREATE EXTENSION IF NOT EXISTS vector")
    return make_conninfo(admin_url, dbname=database_name, user=APP_LOGIN, password=APP_LOGIN)


def template_name(local):
    return os.environ["ROLEWATCH_TEST_TEMPLATE"] + ("_local" if local else "")


def migrated_template(*, local):
    """The run's migrated database that tests copy, built by whichever worker asks first. `local` adds the local
    workspace."""
    cluster_roles()
    name = template_name(local)
    with psycopg.connect(os.environ["ROLEWATCH_TEST_DB_URL"], autocommit=True) as admin:
        admin.execute(CLUSTER_LOCK)
        if admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone() is None:
            try:
                with pytest.MonkeyPatch.context() as env:
                    env.setenv("DATABASE_URL", create_database(admin, name))
                    migrations.migrate(provision_local=local)
            except BaseException:
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
                raise
    return name


@contextmanager
def temporary_database(template="template1"):
    cluster_roles()
    database_name = f"rolewatch_test_{uuid4().hex}"
    with psycopg.connect(os.environ["ROLEWATCH_TEST_DB_URL"], autocommit=True) as admin:
        try:
            yield create_database(admin, database_name, template)
        finally:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(database_name)))


@pytest.fixture
def database_environment(monkeypatch):
    monkeypatch.delenv("ROLEWATCH_AUTH_MODE", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")


@pytest.fixture
def unmigrated_database(database_environment, monkeypatch):
    """Provide an empty database for tests that migrate it themselves."""
    with temporary_database() as url:
        monkeypatch.setenv("DATABASE_URL", url)
        yield


@pytest.fixture
def operator_url():
    """The superuser's connection to the test's database, for steps the app login may not take."""
    return lambda: make_conninfo(os.environ["ROLEWATCH_TEST_DB_URL"],
                                 dbname=conninfo_to_dict(os.environ["DATABASE_URL"])["dbname"])


@pytest.fixture
def disposable_database(database_environment, monkeypatch):
    """Isolate tests that exercise real commits or multiple connections."""
    with temporary_database(migrated_template(local=False)) as url:
        monkeypatch.setenv("DATABASE_URL", url)
        yield


@pytest.fixture
def local_workspace():
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        yield


@pytest.fixture
def workspace_database(database_environment, monkeypatch, local_workspace):
    with temporary_database(migrated_template(local=True)) as url:
        monkeypatch.setenv("DATABASE_URL", url)
        yield


@pytest.fixture(scope="session")
def rollback_database():
    with temporary_database(migrated_template(local=True)) as url:
        yield url


@pytest.fixture
def conn(rollback_database, database_environment, local_workspace, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", rollback_database)
    with store.db() as connection, connection.transaction(force_rollback=True):
        monkeypatch.setattr(paid_usage, "db", lambda: nullcontext(connection))
        yield connection
    # Saved screening replies commit on their own connection, so the next test asks the model again.
    with store.db(control=True) as cleanup:
        cleanup.execute("DELETE FROM screening_replies")


@pytest.fixture
def api_client(monkeypatch, conn):
    for routes in (api_jobs, api_admin, api_matching, api_profile):
        monkeypatch.setattr(routes, "db", lambda: nullcontext(conn))
    # Entering the app lifespan would open a separate pool.
    return TestClient(api.app)


@pytest.fixture
def profile():
    return {"facts": [], "languages": []}


@pytest.fixture
def exa_transport(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace

    from rolewatch import source_http

    state = SimpleNamespace(requests=[], body=b"", error=None)

    def open_request(request, **kwargs):
        state.requests.append(request)
        if state.error:
            raise state.error
        return BytesIO(state.body)

    monkeypatch.setattr(source_http.OPENER, "open", open_request)
    return state


@pytest.fixture(scope="session")
def workos_signing_key():
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def hosted_worker_email(monkeypatch):
    """The settings a hosted worker needs to email the admin about stops. Nothing is sent."""
    monkeypatch.setenv("RESEND_API_KEY", "fixture")
    monkeypatch.setenv("ROLEWATCH_INVITE_FROM_EMAIL", "invites@rolewatch.example")
    monkeypatch.setenv("ROLEWATCH_AUTH_CALLBACK_URL", "https://rolewatch.example/auth/callback")
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_admin")
    monkeypatch.setattr(source_http.OPENER, "open", lambda *_args, **_kwargs: BytesIO(b'{"id":"fixture"}'))


@pytest.fixture
def token(monkeypatch, workos_signing_key):
    from datetime import datetime, timedelta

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
        now = datetime.now(UTC)
        claims = {'iss': issuer, 'client_id': 'client_test', 'sub': subject,
                  'sid': f'session_{subject}', 'auth_time': int(now.timestamp()),
                  'iat': now, 'exp': now + expires_in, 'email': email, 'email_verified': True}
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048) if wrong_signature else workos_signing_key
        encoded = jwt.encode({**claims, **changes}, key, algorithm='RS256', headers={'kid': 'rolewatch-test-key'})
        return {'Authorization': 'Bearer ' + encoded}

    return sign


@pytest.fixture
def pilot_client(disposable_database, token):
    with TestClient(api.app) as client:
        yield client
