import gc
from contextlib import ExitStack
from concurrent.futures import CancelledError, ThreadPoolExecutor
from decimal import Decimal
from time import sleep
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.errors import (ForeignKeyViolation, InsufficientPrivilege, InvalidTextRepresentation,
                            LockNotAvailable)
from psycopg.types.json import Jsonb

from tests.search_fixtures import (ingest_fixture, list_in_index, new_workspace, record_absences, record_presence,
                                   refresh_index, version_posting)

from rolewatch.criteria import SearchCriteria
from rolewatch import screening_runs
from rolewatch import (api, api_jobs, api_matching, api_profile, index_crawl, job_store, migrations, pilot, store,
                       worker, workspace_store)
from rolewatch.config import INDEX_WORKSPACE_ID
from rolewatch.employer_names import employer_key
from rolewatch.paid_usage import (BACKGROUND_CEILING, INFERENCE_CEILING, SHARED_READS_BUDGET, PaidUsageLimit,
                                  daily_budget, record_usage, reserve_call)
from datetime import UTC

def workspace_scope(subject):
    workspace_id = workspace_store.workspace_id_for_subject(subject)
    if workspace_id is None:
        raise store.WorkspaceNotFound(subject)
    return store.bind_workspace(workspace_id)


def insert_job(job_id, company='Example'):
    with store.db() as conn:
        conn.execute('''INSERT INTO jobs(id,title,company,url,current_version,posting)
            VALUES (%s, 'Engineer', %s, 'https://example.test/job', 'v1', %s)''',
            (job_id, company, Jsonb({'raw': {}})))


def test_company_block_matches_existing_jobs_and_new_leads(disposable_database):
    from rolewatch.queues import NOT_BLOCKED

    with store.bind_workspace(new_workspace('user_company_block')):
        company = '  Straße\t Labs  '
        insert_job('existing', company)
        with store.db() as conn:
            conn.execute('UPDATE jobs SET employer_key=%s', (employer_key(company),))
        alias = api_matching.block_company(api_matching.BlockCompanyRequest(name='Straße Labs', blocked=True))['name']
        with store.db() as conn:
            assert not conn.execute(f'SELECT 1 FROM jobs j WHERE {NOT_BLOCKED}').fetchone()
            assert workspace_store.employer_blocked(conn, [employer_key(company)])
        api_matching.block_company(api_matching.BlockCompanyRequest(name=alias, blocked=False))
        with store.db() as conn:
            assert conn.execute(f'SELECT 1 FROM jobs j WHERE {NOT_BLOCKED}').fetchone()
            assert not workspace_store.employer_blocked(conn, [employer_key(company)])
        # Another spelling of the employer, with its legal form, blocks it too, and so does the name the inbox shows.
        api_matching.block_company(api_matching.BlockCompanyRequest(name='STRASSE-LABS GmbH', blocked=True))
        with store.db() as conn:
            assert workspace_store.employer_blocked(conn, [employer_key(company)])
        api_matching.block_company(api_matching.BlockCompanyRequest(name='STRASSE-LABS GmbH', blocked=False))
        with store.db(control=True) as conn:
            conn.execute("INSERT INTO rolewatch_index.employers VALUES ('strasselabs','Strasse Laboratories',2)")
        api_matching.block_company(api_matching.BlockCompanyRequest(name='strasse laboratories', blocked=True))
        with store.db() as conn:
            assert not conn.execute(f'SELECT 1 FROM jobs j WHERE {NOT_BLOCKED}').fetchone()
        assert api_matching.companies()['blocked'] == ['strasse laboratories']


@pytest.mark.parametrize("workos", [True, False], ids=["workos-on-local", "local-on-workos"])
def test_entry_points_reject_a_database_for_the_other_auth_mode(unmigrated_database, token, monkeypatch, workos):
    migrations.migrate(provision_local=workos)
    if not workos:
        new_workspace("user_existing")
        monkeypatch.delenv("ROLEWATCH_AUTH_MODE")
    match = "Use a separate database for WorkOS" if workos else "Use a separate database for local Rolewatch"
    monkeypatch.setattr(worker, "worker_loop", lambda *_: pytest.fail("Worker started"))
    monkeypatch.setattr("sys.argv", ["rolewatch.pilot", "migrate"])
    for start in (pilot.main, worker.main):
        with pytest.raises(RuntimeError, match=match):
            start()
    with pytest.raises(RuntimeError, match=match), TestClient(api.app):
        pytest.fail("API started")
    migrations.require_database_schema(local=workos)


def test_a_starting_service_waits_for_the_deploys_migration(unmigrated_database, monkeypatch):
    with pytest.raises(RuntimeError, match="needs an upgrade"):
        migrations.require_database_schema(local=False, wait_seconds=0)
    # The pre-deploy migration finishes while the service polls.
    monkeypatch.setattr(migrations, "sleep", lambda _: migrations.migrate())
    migrations.require_database_schema(local=False, wait_seconds=60)


def test_a_deploys_migration_waits_for_the_old_worker_to_drain(unmigrated_database, monkeypatch):
    old_worker = ExitStack()
    assert old_worker.enter_context(store.worker_slot())
    with monkeypatch.context() as stuck:
        stuck.setattr(migrations, "MIGRATION_DRAIN_SECONDS", 0)
        with pytest.raises(RuntimeError, match="still holds the worker slot"):
            migrations.migrate()
    monkeypatch.setattr(migrations, "sleep", lambda _: old_worker.close())
    assert migrations.migrate() == len(migrations.MIGRATIONS)
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_control.schema_migrations")
        conn.execute("INSERT INTO rolewatch_control.schema_migrations VALUES (77)")
    with pytest.raises(RuntimeError, match="older than the baseline"):
        migrations.migrate()


def test_posting_identity_lock_is_scoped_to_its_workspace(disposable_database, monkeypatch, profile):
    alice = new_workspace('user_alice')
    bob = new_workspace('user_bob')
    monkeypatch.setenv('DATABASE_URL', make_conninfo(store.database_url(), options='-c lock_timeout=1000'))
    posting = {'company': 'Example', 'title': 'Engineer', 'key': 'web:first',
               'url': 'https://example.test/jobs/first', 'description': 'First posting'}
    other = {**posting, 'key': 'web:second', 'url': 'https://example.test/jobs/second'}
    # The description both workspaces name is one shared text, stored already as an index posting's is. Two workspaces
    # saving the same new text at once is the one case where the second waits for the first.
    with store.db(control=True) as conn:
        first_opening, other_opening = [
            {'id': opening_id, 'posting': listed, 'identity_keys': job_store.identity_keys(listed)}
            for listed, opening_id in (list_in_index(conn, posting), list_in_index(conn, other))]

    with store.bind_workspace(alice), store.db() as first:
        assert job_store.ingest_posting(first, first_opening, profile, workspace_store.enqueue_run(first, 'search'))[1]
        with store.bind_workspace(bob), store.db() as second:
            assert job_store.ingest_posting(second, first_opening, profile, workspace_store.enqueue_run(second, 'search'))[1]
        assert reserve_call('openai', Decimal('0.01'))[0] == alice
        with pytest.raises(LockNotAvailable), store.db() as competing:
            job_store.ingest_posting(competing, other_opening, profile, workspace_store.enqueue_run(competing, 'search'))


def test_every_account_and_the_index_share_the_daily_inference_ceiling(disposable_database, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_admin")
    monkeypatch.setenv("INFERENCE_DAILY_USD", "1")  # Background work stops at $0.75.
    admin, member = new_workspace("user_admin"), new_workspace("user_member")
    with store.bind_workspace(admin):
        reserve_call("openai", Decimal("0.10"))  # The admin has no monthly budget, but the ceiling counts it.
    with store.bind_workspace(INDEX_WORKSPACE_ID):
        with daily_budget("index_facts"):
            reserve_call("openai", Decimal("0.30"))
            with pytest.raises(PaidUsageLimit) as error:
                reserve_call("openai", Decimal("0.50"))
            assert error.value.reason == BACKGROUND_CEILING
        with daily_budget(SHARED_READS_BUDGET):  # A read a user waits on keeps the share background work leaves.
            reserve_call("openai", Decimal("0.25"))
    with store.bind_workspace(member), pytest.raises(PaidUsageLimit) as error:
        reserve_call("openai", Decimal("0.40"))
    assert error.value.reason == INFERENCE_CEILING


def test_api_pool_reuses_connections_without_leaking_workspace(disposable_database, monkeypatch, token):
    alice = new_workspace('user_alice')
    new_workspace('user_bob')
    with store.bind_workspace(alice):
        insert_job('alice-job')
    monkeypatch.setenv('PGOPTIONS', '-c jit=on -c lock_timeout=500ms')
    pool = store.connection_pool()
    pool.resize(1, 1)
    backend = []

    def observe_role(conn, job_id):
        backend.append(conn.info.backend_pid)
        role = conn.execute("""
            SELECT session_user AS login, current_user AS role, rolsuper, rolbypassrls
            FROM pg_roles WHERE rolname=current_user
        """).fetchone()
        assert role['login'] != role['role'] == 'rolewatch_workspace'
        assert not role['rolsuper'] and not role['rolbypassrls']
        return detail(conn, job_id)

    detail = api_jobs.job_detail
    # Requests share the one-connection pool. The guest preview pool stays real.
    monkeypatch.setattr(api, 'connection_pool', lambda **guests: store.connection_pool(**guests) if guests else pool)
    monkeypatch.setattr(api_jobs, "job_detail", observe_role)
    with TestClient(api.app) as client:
        for _ in range(6):
            assert client.get('/api/jobs/alice-job', headers=token()).status_code == 200
        assert client.get('/api/jobs/alice-job', headers=token('user_bob', 'bob@example.test')).status_code == 404
        assert len(set(backend)) == 1
        with store.bind_connection_pool(pool), store.db(control=True) as conn:
            assert conn.info.backend_pid == backend[0]
            # Control work runs as the login, which like production's owns the schema without superuser rights.
            assert conn.execute("""SELECT current_user = session_user AND NOT rolsuper AND NOT rolbypassrls AS owner
                                   FROM pg_roles WHERE rolname = session_user""").fetchone()['owner']
            assert conn.execute("SHOW jit").fetchone() == {'jit': 'off'}
            assert conn.execute("SHOW idle_in_transaction_session_timeout").fetchone() == {
                'idle_in_transaction_session_timeout': '10min'}
            assert conn.execute("SHOW tcp_user_timeout").fetchone() == {'tcp_user_timeout': '60000'}
            assert conn.execute("SHOW max_parallel_workers_per_gather").fetchone() == {
                'max_parallel_workers_per_gather': '0'}
            # The server probes an idle session every 10 s after 60 s, so one whose container died drops in ~90 s.
            assert conn.execute("SHOW tcp_keepalives_idle").fetchone() == {'tcp_keepalives_idle': '60'}
            assert conn.execute("SHOW lock_timeout").fetchone() == {'lock_timeout': '500ms'}
            assert conn.execute("SELECT current_setting('rolewatch.workspace_id', true) AS scope").fetchone()['scope'] == ''
            conn.execute("SET LOCAL ROLE rolewatch_workspace")
            with pytest.raises(InvalidTextRepresentation), conn.transaction():
                conn.execute("SELECT id FROM jobs").fetchall()

    with pytest.raises(store.WorkspaceNotFound, match="workspace is required"), store.db():
        pytest.fail("A missing workspace opened a database transaction")


def test_workspace_role_blocks_private_registry_reads_and_cross_workspace_writes(disposable_database):
    alice = new_workspace('user_alice')
    bob = new_workspace('user_bob')
    with store.bind_workspace(alice):
        insert_job('alice-job')
        with store.db() as conn:
            run_id = workspace_store.enqueue_run(conn, 'search')
    with store.bind_workspace(bob):
        insert_job('bob-job')
        with store.db() as conn:
            with pytest.raises(InsufficientPrivilege), conn.transaction():
                conn.execute("SELECT email FROM rolewatch_control.workspaces WHERE id=%s", (alice,))
            with pytest.raises(InsufficientPrivilege), conn.transaction():
                conn.execute("INSERT INTO employer_exclusions(workspace_id,key,label) VALUES (%s,'blocked','Blocked')", (alice,))
            with pytest.raises(ForeignKeyViolation), conn.transaction():
                conn.execute("INSERT INTO application_events(job_id,status) VALUES ('alice-job','Submitted')")
            with pytest.raises(ForeignKeyViolation), conn.transaction():
                conn.execute("""INSERT INTO assessments(version,job_id,run_id,input)
                    VALUES ('v1','bob-job',%s,'{}')""", (run_id,))


def test_worker_claims_across_workspaces_on_reused_connections(disposable_database, profile):
    from tests.search_fixtures import POSTING

    alice = new_workspace('user_alice')
    bob = new_workspace('user_bob')
    with store.bind_workspace(bob), store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, 'search')
        assert version_posting(conn, POSTING, profile, run_id)
        record_presence(conn, [job_store.posting_id(POSTING)])
        screening_runs.settle_run(conn, run_id, collected=True)

    with store.connection_pool() as pool, store.bind_connection_pool(pool):
        pool.wait()
        with store.bind_workspace(alice), store.db() as conn:
            backend = conn.info.backend_pid
            assert not conn.execute("SELECT 1 FROM assessments").fetchone()
        with store.db(control=True) as conn:
            assert conn.info.backend_pid == backend
            (task,) = screening_runs.claim_assessments(conn, uuid4())
        with store.bind_workspace(bob), store.db() as conn:
            assert conn.info.backend_pid == backend
            assert conn.execute("SELECT current_user AS role").fetchone()["role"] == "rolewatch_workspace"
            access = conn.execute("""
                SELECT has_column_privilege('rolewatch_control.workspaces','last_assessment_claim_at','SELECT') AS can_read,
                       has_column_privilege('rolewatch_control.workspaces','last_assessment_claim_at','UPDATE') AS can_write
            """).fetchone()
            assert access == {"can_read": False, "can_write": False}
            assert conn.execute("SELECT state FROM assessments").fetchone()["state"] == "running"
        assert task["workspace_id"] == bob and task["run_id"] == run_id


def test_workspace_provisioning_is_atomic_on_retry(disposable_database):
    account = ('user_same', 'same@example.test')
    with ThreadPoolExecutor(max_workers=2) as pool:
        (first, first_created), (second, second_created) = pool.map(
            lambda _: workspace_store.provision_workspace(*account), range(2),
        )
    assert first == second
    assert sorted((first_created, second_created)) == [False, True]
    assert workspace_store.provision_workspace(*account) == (first, False)
    with workspace_scope('user_same'), store.db() as conn:
        assert conn.execute('SELECT count(*) FROM profile').fetchone()['count'] == 1
        assert conn.execute('SELECT count(*) FROM covered_companies').fetchone()['count'] == 0


def test_uncovering_a_company_only_changes_the_callers_workspace(pilot_client, pilot_accounts):
    for subject in ('user_alice', 'user_bob'):
        with workspace_scope(subject):
            insert_job('shared-job')
            with store.db() as conn:
                record_presence(conn, ['shared-job'])
                # The opening ranks below the cut of both searches, so only covering its company keeps the job.
                conn.execute("UPDATE jobs SET ranked=false")
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET employer_key='sharedboard'")

    alice, bob = pilot_accounts
    for account in pilot_accounts:
        assert pilot_client.put('/api/companies/cover', headers=account,
                                json={'name': 'Shared board', 'covered': True}).status_code == 200
    assert pilot_client.put('/api/companies/cover', headers=alice,
                            json={'name': 'Shared board', 'covered': False}).status_code == 200
    assert pilot_client.get('/api/companies', headers=alice).json()['cover'] == []
    assert not pilot_client.get('/api/jobs/shared-job', headers=alice).json()['has_live_source']
    assert [row['name'] for row in pilot_client.get('/api/companies', headers=bob).json()['cover']] == ['Shared board']
    assert pilot_client.get('/api/jobs/shared-job', headers=bob).json()['has_live_source']


def test_pilot_rejects_unauthenticated_requests(pilot_client, token):
    assert pilot_client.get('/api/health').status_code == 200
    assert pilot_client.get('/api/profile').status_code == 401
    assert pilot_client.get('/api/profile', headers={'X-WorkOS-User': 'user_alice'}).status_code == 401
    assert pilot_client.post('/api/onboarding/dismiss').status_code == 401


def test_a_workspace_belongs_to_the_verified_subject(pilot_client, token):
    assert pilot_client.get('/api/profile', headers=token(email_verified=False)).status_code == 403
    alice = token()
    assert pilot_client.get('/api/profile', headers=alice).status_code == 200
    assert pilot_client.put('/api/profile', headers=alice, json={'facts': [], 'languages': ['pt']}).status_code == 200
    # The email is not the identity: the same address under another account gets its own workspace.
    assert pilot_client.get('/api/profile', headers=token('user_impostor')).json()['languages'] == []
    changed_email = token(email='changed@example.test', aud='rolewatch-api')
    assert pilot_client.get('/api/profile', headers=changed_email).json()['languages'] == ['pt']


@pytest.fixture
def pilot_accounts(pilot_client, token):
    alice = token()
    bob = token('user_bob', 'bob@example.test')
    for headers in (alice, bob):
        assert pilot_client.get('/api/profile', headers=headers).status_code == 200
    return alice, bob


def test_onboarding_profile_flow(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    for _ in range(2):
        assert pilot_client.post('/api/onboarding/dismiss', headers=alice).status_code == 200
    assert pilot_client.get('/api/matching', headers=alice).json()['onboarding']['hidden']
    assert 'onboarding_hidden' not in pilot_client.get('/api/profile', headers=alice).json()
    assert pilot_client.get('/api/profile', headers=bob).json()['languages'] == []
    profile = {'facts': [{'id': 'skill-manual-rust', 'text': 'Skill: Rust'}], 'languages': [],
               'missing_skills': ['Python', 'python', 'RUST']}
    assert pilot_client.put('/api/profile', headers=alice, json=profile).json()['missing_skills'] == ['Python']
    assert not pilot_client.get('/api/profile', headers=bob).json().get('missing_skills')
    assert not pilot_client.get('/api/matching', headers=bob).json()['onboarding']['hidden']
    with workspace_scope('user_alice'), store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, 'search')
        conn.execute("UPDATE runs SET state='complete', finished_at=now() WHERE id=%s", (run_id,))
    assert pilot_client.get('/api/matching', headers=alice).json()['latest_pass']['finished_at']
    assert pilot_client.get('/api/matching', headers=bob).json()['latest_pass'] is None


def test_company_cover_block_isolation(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    board = {'name': 'Alice typed this', 'url': 'https://jobs.lever.co/example', 'covered': True}
    assert pilot_client.put('/api/companies/cover', headers=alice, json=board).status_code == 200
    assert pilot_client.put('/api/companies/cover', headers=alice, json={'name': 'Named', 'covered': True}).status_code == 200
    # The index is shared, so it labels the board with the name its URL carries, never the name a workspace typed.
    with store.db(control=True) as conn:
        assert conn.execute('SELECT employer FROM rolewatch_index.sources WHERE url=%s',
                            ('https://api.lever.co/v0/postings/example',)).fetchone()['employer'] == 'example'
    names = lambda headers: [row['name'] for row in pilot_client.get('/api/companies', headers=headers).json()['cover']]
    assert names(alice) == ['Alice typed this', 'Named'] and names(bob) == []
    assert pilot_client.put('/api/companies/block', headers=alice, json={'name': 'Example', 'blocked': True}).status_code == 200
    assert pilot_client.get('/api/companies', headers=alice).json()['blocked'] == ['Example']
    assert pilot_client.get('/api/companies', headers=bob).json()['blocked'] == []
    for name in ('Alice typed this', 'Named'):
        # Bob cannot remove Alice's companies.
        assert pilot_client.put('/api/companies/cover', headers=bob, json={'name': name, 'covered': False}).status_code == 200
    assert names(alice) == ['Alice typed this', 'Named']
    assert pilot_client.put('/api/companies/block', headers=alice, json={'name': 'example', 'blocked': False}).status_code == 200
    assert pilot_client.get('/api/companies', headers=alice).json()['blocked'] == []


def test_job_application_isolation(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    for subject, target_level in (('user_alice', 'senior'), ('user_bob', 'mid')):
        with workspace_scope(subject):
            insert_job('same-opening')
            with store.db() as conn:
                workspace_store.save_profile(conn, {**workspace_store.profile_data(conn), 'criteria': {'target_levels': [target_level]}})
                conn.execute("""INSERT INTO assessments(version,job_id,state,input,result)
                             VALUES ('v1','same-opening','complete','{}',%s)""",
                             (Jsonb({'role_level': {'level': 'senior', 'quote': 'Senior role.'}}),))
            if subject == 'user_alice':
                insert_job('alice-only')
    assert pilot_client.get('/api/jobs/same-opening', headers=alice).json()['role_level']['matches_target'] is True
    assert pilot_client.get('/api/jobs/same-opening', headers=bob).json()['role_level']['matches_target'] is False
    assert pilot_client.get('/api/jobs/alice-only', headers=bob).status_code == 404
    version = 'a' * 64
    with workspace_scope('user_alice'), store.db() as conn:
        conn.execute("UPDATE jobs SET current_version=%s WHERE id='alice-only'", (version,))
        conn.execute("INSERT INTO assessments(version,job_id,state,input,result) VALUES (%s,'alice-only','complete','{}',%s)",
                     (version, Jsonb({'outcome': 'needs_review', 'profile_question': {
                         'experience': 'maintaining APIs', 'fact_id': 'experience-api', 'quote': 'API maintenance required.',
                     }})))
        record_presence(conn, ['alice-only'])
    assert pilot_client.post('/api/jobs/alice-only/review', headers=bob,
                             json={'decision': 'yes', 'version': version}).status_code == 409
    assert pilot_client.get('/api/jobs/alice-only', headers=alice).json()['profile_question']
    assert pilot_client.patch('/api/jobs/alice-only/application', headers=bob, json={'status': 'Stage unknown'}).status_code == 404
    for subject, headers, status in [('user_alice', alice, 'Submitted'), ('user_bob', bob, 'Stage unknown')]:
        assert pilot_client.patch('/api/jobs/same-opening/application', headers=headers, json={'status': status}).status_code == 200
        with workspace_scope(subject), store.db() as conn:
            assert conn.execute('SELECT status FROM application_events').fetchall() == [{'status': status}]
            record_presence(conn, ['same-opening'])
            if subject == 'user_alice':
                record_absences(conn, ['same-opening'])
    detail = pilot_client.get('/api/jobs/same-opening', headers=alice).json()
    assert (detail['status'], detail['posting_status']) == ('Submitted', 'Closed')
    assert pilot_client.get('/api/jobs/same-opening', headers=bob).json()['posting_status'] is None
    assert pilot_client.patch('/api/jobs/alice-only/application', headers=alice, json={'status': 'Submitted'}).status_code == 200
    counts = '/api/jobs/metadata?scope=queues'
    assert pilot_client.get(counts).status_code == 401
    assert pilot_client.get(counts, headers=alice).json()['totals']['applications'] == 2
    assert pilot_client.get(counts, headers=bob).json()['totals']['applications'] == 1
    assert pilot_client.get('/api/stats/applications').status_code == 401
    assert pilot_client.get('/api/stats/skills').status_code == 401
    assert pilot_client.post('/api/stats/skills').status_code == 401
    for headers, total in ((alice, 2), (bob, 1)):
        assert pilot_client.get('/api/stats/applications', headers=headers).json()['applications'] == total
        assert pilot_client.get('/api/stats/skills', headers=headers).json()['all']['applications'] == total


def test_posting_click_isolation(pilot_client, pilot_accounts):
    alice, bob = pilot_accounts
    with workspace_scope('user_alice'):
        insert_job('alice-only')
        insert_job('same-opening')
    with workspace_scope('user_bob'):
        insert_job('same-opening')
    path = '/api/jobs/same-opening'
    action = f'{path}/posting-click'
    assert pilot_client.patch('/api/jobs/alice-only/posting-click', headers=bob, json={'action': 'open'}).status_code == 404
    assert pilot_client.patch(action, headers=alice, json={'action': 'open'}).status_code == 200
    click = pilot_client.get(path, headers=alice).json()
    assert click['posting_clicked_at'] and click['application_event_id'] is None
    assert click['status'] == 'Not applied yet'
    assert pilot_client.patch(action, headers=alice, json={'action': 'dismiss'}).status_code == 200
    assert pilot_client.patch(action, headers=alice, json={'action': 'open'}).status_code == 200
    alice_job = pilot_client.get(path, headers=alice).json()
    bob_job = pilot_client.get(path, headers=bob).json()
    assert alice_job['posting_clicked_at'] == click['posting_clicked_at']
    assert alice_job['application_prompt_dismissed'] is True
    assert bob_job['posting_clicked_at'] is None
    assert bob_job['application_prompt_dismissed'] is False


def test_inbox_visits_stay_in_their_workspace(pilot_client, pilot_accounts):
    alice, _ = pilot_accounts
    assert pilot_client.post('/api/matching/visit', headers=alice).json() == {'visited': True}
    with store.db(control=True) as conn:
        visits = conn.execute("""SELECT auth_subject, inbox_visited_at IS NOT NULL AS visited
            FROM rolewatch_control.workspaces WHERE auth_subject IN ('user_alice','user_bob')
            ORDER BY auth_subject""").fetchall()
    assert visits == [{'auth_subject': 'user_alice', 'visited': True}, {'auth_subject': 'user_bob', 'visited': False}]


def test_onboarding_reflects_saved_profile_and_search_preferences(disposable_database):
    workspace_id = new_workspace('user_new')
    with store.bind_workspace(workspace_id):
        defaults = api_profile.get_criteria()
        assert defaults['titles'] == defaults['skills'] == []
        summary = api_matching.matching_status()
        assert not summary['matching']
        assert summary['onboarding'] == {
            'brief_saved': False, 'has_evidence': False, 'search_completed': False, 'hidden': False,
        }
        api_profile.update_criteria(SearchCriteria(**{**defaults, 'residence': 'PT', 'salary_minimum': 60000, 'skills': ['Build production pipelines']}))
        assert api_matching.matching_status()['onboarding']['brief_saved']
        api_profile.update_profile(api_profile.Profile(facts=[{'id': 'manual-python', 'text': 'Built production pipelines.'}], languages=[]))
        assert api_matching.matching_status()['onboarding']['has_evidence']


@pytest.mark.parametrize('finished_state', ['complete', 'partial'])
def test_onboarding_uses_saved_profile_and_search_history(disposable_database, finished_state):
    workspace_id = new_workspace('user_new')

    def overview():
        return api_matching.matching_status()

    def add_run(state, steps=()):
        with store.db() as conn:
            run_id = workspace_store.enqueue_run(conn, 'search')
            conn.execute("""
                UPDATE runs SET state=%s,
                    finished_at=CASE WHEN %s IN ('complete','partial','error') THEN now() END
                WHERE id=%s
            """, (state, state, run_id))
            for step in steps:
                screening_runs.save_run_step(conn, run_id, name=step["step_id"], **step)

    with store.bind_workspace(workspace_id):
        defaults = api_profile.get_criteria()
        api_profile.update_criteria(SearchCriteria(**{**defaults, 'residence': 'PT', 'salary_minimum': 60000, 'skills': ['Build production pipelines']}))
        api_profile.update_profile(api_profile.Profile(facts=[{'id': 'manual-python', 'text': 'Built production pipelines.'}], languages=[]))
        checked = {'step_id': 'index_match'}
        failed = {'step_id': 'index_match', 'state': 'error'}
        for state, steps in [('queued', []), ('error', [checked]), ('partial', [failed])]:
            add_run(state, steps)
            summary = overview()
            assert not summary['onboarding']['search_completed']
            assert summary['updated_at'] is None
        add_run(finished_state, [checked])
        search_updated_at = overview()['updated_at']
        assert search_updated_at is not None
        add_run('error')
        summary = overview()
        assert summary['updated_at'] == search_updated_at
        assert summary['onboarding']['search_completed']
        assert summary['onboarding']['hidden']
        api_profile.update_profile(api_profile.Profile(facts=[], languages=[]))
        assert overview()['onboarding']['hidden']


def test_worker_requires_migration_before_dispatching(unmigrated_database, monkeypatch):
    monkeypatch.setattr(worker, "SCHEMA_WAIT_SECONDS", 0)
    with store.db(control=True) as conn:
        conn.execute("""CREATE SCHEMA rolewatch_control;
            CREATE TABLE rolewatch_control.workspaces (id uuid PRIMARY KEY, auth_subject text NOT NULL UNIQUE)""")
    gc_state = gc.callbacks.copy(), gc.get_threshold()
    with pytest.raises(RuntimeError, match="Run python -m rolewatch.pilot migrate"):
        worker.main()
    assert (gc.callbacks, gc.get_threshold()) == gc_state


def test_a_refresh_matches_each_workspace_without_waiting_on_a_locked_one(disposable_database):
    for subject in ('user_alice', 'user_bob'):
        with store.bind_workspace(new_workspace(subject)), store.db() as conn:
            workspace_store.save_profile(conn, {"facts": [], "languages": [], "criteria": {
                "residence": "BR", "salary_minimum": 80000, "skills": ["Build data pipelines"],
            }})
    refreshed = refresh_index()
    with workspace_scope("user_alice"), store.db() as editor:
        workspace_store.profile_data(editor, lock=True)
        worker.maintenance_tick()
    with workspace_scope("user_bob"), store.db() as conn:
        assert conn.execute("SELECT kind,scheduled_for FROM runs").fetchall() == [
            {"kind": "search", "scheduled_for": refreshed}]
    with workspace_scope("user_alice"), store.db() as conn:
        assert not conn.execute("SELECT 1 FROM runs").fetchone()
    worker.maintenance_tick()
    with workspace_scope("user_alice"), store.db() as conn:
        assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


def test_a_run_failure_the_worker_cannot_save_exits_it_after_settling_in_flight_usage(
        disposable_database, token, hosted_worker_email, monkeypatch):
    from threading import Event

    workspaces = (new_workspace("user_active"), new_workspace("user_also_active"))
    failing = new_workspace("user_failing")
    expected = set()
    for workspace_id in (*workspaces, failing):
        with store.bind_workspace(workspace_id), store.db() as conn:
            expected.add(workspace_store.enqueue_run(conn, "search"))
    scheduler = new_workspace("user_scheduler")
    with store.bind_workspace(scheduler), store.db() as conn:
        conn.execute("UPDATE profile SET data=%s", (Jsonb({
            "facts": [], "criteria": {"residence": "BR", "skills": ["Build data pipelines"]},
        }),))
    refresh_index()
    started = {workspace_id: Event() for workspace_id in workspaces}
    settled = set()

    def collect(run):
        workspace_id = store.current_workspace_id()
        if workspace_id == failing:
            assert all(ready.wait(5) for ready in started.values())
            raise RuntimeError("Collection failed")
        call = reserve_call("openai", Decimal("0.05"))
        started[workspace_id].set()
        while True:
            try:
                with store.db() as conn:
                    store.check_run_cancelled(conn, run["id"])
            except CancelledError:
                record_usage(call, estimated_dollars=Decimal("0.03"))
                with pytest.raises(CancelledError):
                    reserve_call("openai", Decimal("0.05"))
                settled.add(workspace_id)
                raise
            sleep(0.02)

    with monkeypatch.context() as failure:
        failure.setattr(worker, "process_run", collect)
        failure.setattr(worker, "queue_refresh_match", lambda *_: None)
        failure.setattr(screening_runs, "mark_run_failed", Mock(side_effect=RuntimeError("Run failure was not saved")))
        failure.setattr(index_crawl, "crawl_tick", lambda *_: None)
        with pytest.raises(RuntimeError, match="Run failure was not saved"):
            worker.main()
    assert settled == set(workspaces)
    with store.db(control=True) as conn:
        usage = conn.execute("SELECT calls,reserved_dollars,estimated_dollars FROM rolewatch_control.provider_usage").fetchall()
        assert usage == [{"calls": 1, "reserved_dollars": 0, "estimated_dollars": Decimal("0.03")}] * 2
    # Dormant, the scheduler gets no search of its own, so only the interrupted runs are claimed.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_control.workspaces SET last_activity_at=now()-interval '30 days' WHERE id=%s",
                     (scheduler,))
    worker.maintenance_tick()
    with store.db(control=True) as conn:
        assert {screening_runs.claim_run(conn, uuid4())["id"] for _ in expected} == expected


def test_fifty_workspaces_matched_after_a_refresh_wait_for_worker_capacity(disposable_database, token, hosted_worker_email, monkeypatch,
                                                             capsys):
    import json
    from datetime import datetime, timedelta
    from threading import Event, Lock

    workspaces = {new_workspace(f"user_scheduled_{index}") for index in range(50)}
    with store.db(control=True) as conn:
        conn.execute("UPDATE profile SET data=%s", (Jsonb({
            "facts": [], "criteria": {"residence": "BR", "skills": ["Build data pipelines"]},
        }),))
    refresh_index(datetime.now(UTC) - timedelta(minutes=2))
    with ThreadPoolExecutor(max_workers=2) as workers:
        for task in [workers.submit(worker.maintenance_tick) for _ in range(2)]:
            task.result(timeout=8)
    worker.maintenance_tick()
    with store.db(control=True) as conn:
        assert conn.execute("SELECT DISTINCT state FROM runs").fetchall() == [{"state": "queued"}]
        assert conn.execute("SELECT count(*) AS n FROM runs").fetchone()["n"] == len(workspaces)

    full, release, stop = Event(), Event(), Event()
    active = set()
    completed = set()
    lock = Lock()

    def collect(run):
        with lock:
            active.add(run["workspace_id"])
            assert len(active) <= worker.CONCURRENT_RUNS
            if len(active) == worker.CONCURRENT_RUNS:
                full.set()
        assert release.wait(10)
        with store.db() as conn:
            store.check_run_cancelled(conn, run["id"], lock=True)
            screening_runs.save_run_step(conn, run["id"], "fixture", "Fixture board")
            screening_runs.settle_run(conn, run["id"], collected=True)
        with lock:
            active.remove(run["workspace_id"])
            completed.add(run["workspace_id"])

    def tick(_):
        if stop.wait(0.03):
            raise StopIteration

    monkeypatch.setattr(worker, "process_run", collect)
    monkeypatch.setattr(worker, "sleep", tick)
    # An empty index's crawl would finish at once and be a second refresh.
    monkeypatch.setattr(index_crawl, "crawl_tick", lambda *_: None)
    with ThreadPoolExecutor(max_workers=1) as process:
        running = process.submit(worker.main)
        try:
            assert full.wait(8)
            with store.db(control=True) as conn:
                queued = conn.execute("SELECT count(*) AS n FROM runs WHERE state='queued'").fetchone()["n"]
                assert queued == len(workspaces) - worker.CONCURRENT_RUNS
            release.set()
            for _ in range(160):
                with lock:
                    if completed == workspaces:
                        break
                sleep(0.05)
            else:
                pytest.fail(f"Only {len(completed)} of {len(workspaces)} workspaces collected")
        finally:
            release.set()
            stop.set()
        with pytest.raises(StopIteration):
            running.result(timeout=5)
    with store.db(control=True) as conn:
        assert conn.execute("SELECT state,count(*) AS n FROM runs GROUP BY state").fetchall() == [
            {"state": "complete", "n": len(workspaces)},
        ]
    delayed = [row for row in map(json.loads, capsys.readouterr().out.splitlines())
               if row["message"] == "scheduled_run_delayed"]
    assert len(delayed) == len(workspaces)
    assert {row["workspace_id"] for row in delayed} == set(map(str, workspaces))


def test_assessment_claims_share_capacity_and_final_attempts_are_isolated(disposable_database):
    from tests.search_fixtures import POSTING

    busy, waiting = (new_workspace(f"user_{name}") for name in ("busy", "waiting"))
    for workspace_id, count in ((busy, screening_runs.CONCURRENT_ASSESSMENTS + 1), (waiting, 1)):
        with store.bind_workspace(workspace_id), store.db() as conn:
            run_id = workspace_store.enqueue_run(conn, "search")
            for index in range(count):
                posting = {**POSTING, "key": f"fixture:{index}", "url": f"https://example.test/jobs/{index}"}
                job_id, _ = ingest_fixture(conn, posting, {"facts": [], "languages": []}, run_id)
                conn.execute("UPDATE assessments SET run_id=NULL WHERE job_id=%s", (job_id,))
                record_presence(conn, [job_store.posting_id(posting)])
    first_worker, second_worker = uuid4(), uuid4()
    with store.db(control=True) as conn:
        first = screening_runs.claim_assessments(conn, first_worker)
        assert {item["workspace_id"] for item in first[:2]} == {busy, waiting}
        assert len(first) == screening_runs.CONCURRENT_ASSESSMENTS
        final_attempt, behind = (row["version"] for row in conn.execute("""
            UPDATE assessments SET priority_requested=true WHERE state='queued' RETURNING version"""))
        conn.execute("""UPDATE assessments SET attempts=%s,queued_at=queued_at-interval '1 minute'
                        WHERE version=%s""", (screening_runs.MAX_ATTEMPTS - 1, final_attempt))

    def finish(task):
        with store.bind_workspace(task["workspace_id"]), store.db() as conn:
            screening_runs.finish_assessment(conn, task, {"outcome": "excluded"})

    finished = next(task for task in first if task["workspace_id"] == waiting)
    finish(finished)
    with store.bind_workspace(waiting), store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "rescreen")
        ordinary = {**POSTING, "key": "fixture:ordinary", "url": "https://example.test/jobs/ordinary"}
        assert version_posting(conn, ordinary, {"facts": [], "languages": []}, run_id)
        screening_runs.settle_run(conn, run_id, collected=True)
    with store.db(control=True) as conn:
        # A final attempt waits for an idle worker without holding back the requested check behind it.
        (requested,) = screening_runs.claim_assessments(conn, second_worker, slots=1)
        assert requested["version"] == behind
        (next_check,) = screening_runs.claim_assessments(conn, second_worker, slots=1)
        assert next_check["job_id"] == job_store.posting_id(ordinary)
    for task in [*first, requested, next_check]:
        if task is not finished:
            finish(task)

    with store.db(control=True) as conn:
        final, = screening_runs.claim_assessments(conn, second_worker)
        assert final["workspace_id"] == busy
        assert final["attempts"] == screening_runs.MAX_ATTEMPTS - 1
        assert conn.execute("SELECT count(*) AS n FROM assessments WHERE state='running'").fetchone()["n"] == 1
    with store.bind_workspace(busy), store.db() as conn:
        assert screening_runs.start_final_attempt(conn, final)


def test_assessment_batches_rotate_between_workspaces_after_quick_completions(disposable_database, profile):
    from datetime import datetime, timedelta

    from tests.search_fixtures import POSTING

    count = screening_runs.CONCURRENT_ASSESSMENTS
    workspaces = [new_workspace(f"user_fair_{i}") for i in range(count + 1)]
    for age, workspace_id in enumerate(reversed(workspaces)):
        with store.bind_workspace(workspace_id), store.db() as conn:
            run_id = workspace_store.enqueue_run(conn, "search", created_at=datetime.now(UTC) - timedelta(minutes=age))
            for index in range(2):
                posting = {**POSTING, "key": f"fixture:{index}", "url": f"https://example.test/jobs/{index}"}
                assert version_posting(conn, posting, profile, run_id)
                record_presence(conn, [job_store.posting_id(posting)])
            screening_runs.settle_run(conn, run_id, collected=True)

    with store.db(control=True) as conn:
        first = screening_runs.claim_assessments(conn, uuid4())
    assert {task["workspace_id"] for task in first} == set(workspaces[:-1])
    for task in first:
        with store.bind_workspace(task["workspace_id"]), store.db() as conn:
            screening_runs.finish_assessment(conn, task, {"outcome": "strong"})
    with store.db(control=True) as conn:
        second = screening_runs.claim_assessments(conn, uuid4())
    assert second[0]["workspace_id"] == workspaces[-1]


def test_a_new_worker_waits_for_the_one_it_replaces(disposable_database, monkeypatch):
    draining, waits = [], []
    monkeypatch.setattr(store, "worker_draining", lambda: bool(draining))
    monkeypatch.setattr(store, "sleep", lambda _: waits.append(1) or draining.append(1))
    with store.worker_slot() as old:
        assert old
        # It waits while the old worker holds the slot, and gives up when a newer deploy replaces it meanwhile.
        with store.worker_slot() as superseded:
            assert not superseded
        assert waits
    draining.clear()
    with store.worker_slot() as new:
        assert new
