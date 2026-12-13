from uuid import uuid4

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, time, timedelta, UTC
from decimal import Decimal
from io import BytesIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest
import httpx
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from openai import APIStatusError
from psycopg import OperationalError
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from rolewatch import screening_runs, api, exa_client, paid_usage, resume, source_http, stops, store, worker
from rolewatch.config import INDEX_WORKSPACE_ID, LOCAL_WORKSPACE_ID, OPENAI_MODEL
from rolewatch.paid_usage import (INFERENCE_CEILING, MONTHLY_BUDGET_SINCE, MONTHLY_PROVIDER_BUDGET, PaidUsageLimit, background_work, bind_provider_claim_check, daily_budget,
                                  invoke_openai, record_usage, reserve_call, shared_read)
from rolewatch.telemetry import context, event
from tests.search_fixtures import POSTING, ingest_fixture, record_presence, refresh_index


def test_public_beta_feedback_is_saved_and_only_admins_can_read_it(pilot_client, token, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    admin, member = token(), token("user_bob", "bob@example.test")
    for email, headers in (("alice@example.test", admin), ("bob@example.test", member)):
        store.allow_workspace_email(email)
        assert pilot_client.get("/api/session", headers=headers).status_code == 200

    submit, review = "/internal/product-feedback", "/api/admin/product-feedback"
    seen = f"{review}/seen"
    submission_id = str(uuid4())
    for invalid in (" ", "a" * 2001, "contains\x00null"):
        assert pilot_client.post(submit, json={"submission_id": submission_id, "message": invalid}).status_code == 422
    payload = {"submission_id": submission_id, "message": "  Search stalled.\nThen I retried.  "}
    assert pilot_client.post(submit, json=payload).status_code == 201
    assert pilot_client.post(submit, json=payload).status_code == 201
    assert pilot_client.get(review).status_code == 401
    assert pilot_client.get(review, headers=member).status_code == 403
    response = pilot_client.get(review, headers=admin)
    assert response.status_code == 200
    data = response.json()
    assert [item["message"] for item in data["entries"]] == ["Search stalled.\nThen I retried."]
    assert data["next_before"] is None
    assert data["new_count"] == 1
    oldest_id = data["entries"][0]["id"]
    assert pilot_client.put(seen, json={"through_id": oldest_id}).status_code == 401
    assert pilot_client.put(seen, headers=member, json={"through_id": oldest_id}).status_code == 403
    with store.db(control=True) as conn:
        assert not conn.execute("""SELECT has_table_privilege('rolewatch_workspace',
            'rolewatch_control.product_feedback', 'SELECT') AS can_read""").fetchone()["can_read"]
        conn.execute("""INSERT INTO rolewatch_control.product_feedback (submission_id, message)
            SELECT gen_random_uuid(), format('Message %s', n) FROM generate_series(1, 25) n""")
    page = pilot_client.get(review, headers=admin).json()
    assert len(page["entries"]) == 25
    assert page["entries"][0]["message"] == "Message 25"
    assert page["new_count"] == 26
    older = pilot_client.get(review, headers=admin, params={"before": page["next_before"]}).json()
    assert older["entries"] == data["entries"]
    assert older["next_before"] is None

    # An arrival after the displayed page stays new, including after a delayed retry.
    newest_seen = page["entries"][0]["id"]
    assert pilot_client.post(submit, json={"submission_id": str(uuid4()), "message": "Arrived later"}).status_code == 201
    assert pilot_client.put(seen, headers=admin, json={"through_id": newest_seen + 1000}).status_code == 404
    assert pilot_client.put(seen, headers=admin, json={"through_id": newest_seen}).json() == {"new_count": 1}
    assert pilot_client.put(seen, headers=admin, json={"through_id": oldest_id}).json() == {"new_count": 1}
    assert pilot_client.get(review, headers=admin).json()["new_count"] == 1
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_bob")
    assert pilot_client.get(review, headers=member).json()["new_count"] == 27


def test_only_admin_can_invite_an_email(pilot_client, token, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    alice, bob = token(), token("user_bob", "bob@example.test")
    for email, headers in (("alice@example.test", alice), ("bob@example.test", bob)):
        store.allow_workspace_email(email)
        assert pilot_client.get("/api/session", headers=headers).status_code == 200
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.invitations(email) VALUES ('legacy@example.test')")

    path = "/api/admin/invitations/approve"
    workspaces = "/api/admin/workspaces"
    requests = "/internal/invite-requests"
    invite = {"email": "  New.User@Example.test  ", "send_email": True}
    newcomer = token("user_new", "new.user@example.test")
    assert pilot_client.post(path, json=invite).status_code == 401
    assert pilot_client.post(path, headers=bob, json=invite).status_code == 403
    assert pilot_client.post(requests, json={"email": "invalid address"}).status_code == 422
    def unavailable_recipient_lookup():
        raise OperationalError("Admin lookup unavailable")

    with monkeypatch.context() as lookup:
        lookup.setattr(api, "db", unavailable_recipient_lookup)
        for address in (invite["email"], "bob@example.test", "legacy@example.test"):
            assert pilot_client.post(requests, json={
                "email": address, "source": "private@example.test",
            }).json() == {"ok": True}
    assert pilot_client.get("/api/session", headers=newcomer).status_code == 403
    [first_request] = pilot_client.get(workspaces, headers=alice).json()["invite_requests"]
    assert first_request["email"] == "new.user@example.test"
    assert first_request["source"] is None
    for source in ("linkedin", "reddit"):
        assert pilot_client.post(requests, json={"email": first_request["email"], "source": source}).status_code == 201
    assert pilot_client.get(workspaces, headers=alice).json()["invite_requests"] == [
        {**first_request, "source": "linkedin"},
    ]

    invalid = pilot_client.post(path, headers=alice, json={"email": "new user@example.test"})
    assert invalid.status_code == 422
    for _ in range(2):
        response = pilot_client.post(path, headers=alice, json=invite)
        assert response.status_code == 200
        assert response.json() == {"email": "new.user@example.test", "status": "ready", "email_sent": False}

    overview = pilot_client.get(workspaces, headers=alice).json()
    assert overview["invite_requests"] == []
    assert [(row["email"], row["source"]) for row in overview["invitations"]] == [
        ("legacy@example.test", None), ("new.user@example.test", "linkedin"),
    ]
    assert pilot_client.get("/api/session", headers=newcomer).status_code == 200
    assert pilot_client.get(workspaces, headers=alice).json()["invitations"] == [
        {"email": "legacy@example.test", "approved_at": None, "email_sent_at": None, "source": None},
    ]
    assert pilot_client.post(path, headers=alice, json=invite).json()["status"] == "already_joined"
    changed_email = token("user_new", "changed@example.test")
    assert pilot_client.get("/api/session", headers=changed_email).status_code == 200
    joined = pilot_client.get(workspaces, headers=alice).json()["workspaces"]
    assert next(row["invite_source"] for row in joined if row["email"] == "changed@example.test") == "linkedin"
    assert pilot_client.post(path, headers=alice, json=invite).json()["status"] == "already_used"
    legacy = {"email": "legacy@example.test", "approved_at": None}
    assert pilot_client.post("/api/admin/invitations/cancel", headers=alice, json=legacy).json() == {"canceled": True}


@pytest.mark.parametrize("had_untagged_request", [False, True])
def test_tagged_request_cannot_attribute_an_existing_workspace(pilot_client, token, monkeypatch, had_untagged_request):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    requests = "/internal/invite-requests"
    email = "alice@example.test"
    if had_untagged_request:
        assert pilot_client.post(requests, json={"email": email}).status_code == 201
    store.allow_workspace_email(email)
    admin = token()
    assert pilot_client.get("/api/session", headers=admin).status_code == 200

    current_email = "alice-renamed@example.test"
    assert pilot_client.get("/api/session", headers=token(email=current_email)).status_code == 200
    for address in (email, current_email):
        response = pilot_client.post(requests, json={"email": address, "source": "google_ads"})
        assert response.status_code == 201
        assert response.json() == {"ok": True}
    overview = pilot_client.get("/api/admin/workspaces", headers=admin).json()
    assert overview["workspaces"][0]["email"] == current_email
    assert overview["workspaces"][0]["invite_source"] is None
    with store.db(control=True) as conn:
        rows = conn.execute("SELECT email, source FROM rolewatch_control.invite_requests").fetchall()
    assert rows == ([{"email": email, "source": None}] if had_untagged_request else [])


def test_existing_only_sign_in_leaves_an_invitation_pending(pilot_client, token):
    headers = token()
    store.allow_workspace_email("alice@example.test")
    existing_only = "/api/session/existing"

    assert pilot_client.get(existing_only, headers=headers).status_code == 412
    assert store.workspace_id_for_subject("user_alice") is None
    assert pilot_client.get("/api/session", headers=headers).status_code == 200
    assert pilot_client.get(existing_only, headers=headers).status_code == 200


def test_signup_is_open_by_default_and_can_return_to_invite_only(pilot_client, token, monkeypatch):
    monkeypatch.delenv("ROLEWATCH_INVITE_ONLY")
    monkeypatch.delenv("ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES", raising=False)
    session = "/api/session"
    requests = "/internal/invite-requests"
    invite_request = {"email": "bob@example.test"}

    assert pilot_client.post(requests, json=invite_request).status_code == 404
    assert pilot_client.get(session, headers=token(email_verified=False)).status_code == 403
    assert pilot_client.get(session, headers=token()).json()["open_signup_completed"] is True

    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "true")
    assert pilot_client.get(session, headers=token()).json()["open_signup_completed"] is False
    assert pilot_client.get(session, headers=token("user_bob", invite_request["email"])).status_code == 403
    assert pilot_client.post(requests, json=invite_request).status_code == 201


def test_open_signup_stops_at_the_workspace_cap(pilot_client, token, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    store.allow_workspace_email("alice@example.test")
    assert pilot_client.get("/api/session", headers=token()).status_code == 200
    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "false")
    monkeypatch.setenv("ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES", "2")

    def sign_in(name):
        return pilot_client.get("/api/session", headers=token(f"user_{name}", f"{name}@example.test")).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = dict(zip(("bob", "chris"), pool.map(sign_in, ("bob", "chris"))))
    assert sorted(attempts.values()) == [200, 409]

    invitation = pilot_client.post("/api/admin/invitations/approve", headers=token(), json={
        "email": "evan@example.test", "send_email": True,
    })
    assert invitation.json() == {"email": "evan@example.test", "status": "waiting_for_capacity"}
    admin = pilot_client.get("/api/admin/workspaces", headers=token()).json()
    assert [row["email"] for row in admin["invitations"]] == ["evan@example.test"]
    assert admin["invite_only"] is False
    assert admin["occupied_seats"] == admin["workspace_limit"] == 2
    assert sign_in("evan") == 409
    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "true")
    assert pilot_client.get("/api/admin/workspaces", headers=token()).json()["invite_only"] is True
    assert sign_in("evan") == 409
    monkeypatch.delenv("ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES")
    assert sign_in("evan") == 200
    for name, status in attempts.items():
        assert sign_in(name) == (200 if status == 200 else 403)


def test_blocking_a_workspace_frees_a_signup_seat(pilot_client, token, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "false")
    monkeypatch.setenv("ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES", "2")
    store.allow_workspace_email("alice@example.test")
    assert pilot_client.get("/api/session", headers=token()).status_code == 200
    assert pilot_client.get("/api/session", headers=token("user_bob", "bob@example.test")).status_code == 200

    chris = token("user_chris", "chris@example.test")
    assert pilot_client.get("/api/session", headers=chris).status_code == 409
    bob_id = store.workspace_id_for_subject("user_bob")
    assert pilot_client.patch(f"/api/admin/workspaces/{bob_id}", headers=token(),
                              json={"blocked": True, "reason": "Pilot abuse"}).status_code == 200
    overview = pilot_client.get("/api/admin/workspaces", headers=token()).json()
    assert len(overview["workspaces"]) == 2
    assert overview["occupied_seats"] == 1
    # The blocked seat is reclaimed, so a new account can take its place.
    assert pilot_client.get("/api/session", headers=chris).status_code == 200
    # Bob's seat is taken now, so unblocking him would exceed the cap.
    unblock = pilot_client.patch(f"/api/admin/workspaces/{bob_id}", headers=token(),
                                 json={"blocked": False, "reason": "Appeal"})
    assert unblock.status_code == 409 and "pilot is full" in unblock.json()["detail"]
    assert pilot_client.get("/api/session", headers=token("user_bob", "bob@example.test")).status_code == 423


def test_worker_retries_one_email_for_a_new_invite_request(pilot_client, token, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    monkeypatch.setenv("RESEND_API_KEY", "test-key")
    monkeypatch.setenv("ROLEWATCH_INVITE_FROM_EMAIL", "invites@rolewatch.example")
    monkeypatch.setenv("ROLEWATCH_AUTH_CALLBACK_URL", "https://rolewatch.example/auth/callback")
    store.allow_workspace_email("alice@example.test")
    admin = token()
    assert pilot_client.get("/api/session", headers=admin).status_code == 200

    attempts = []

    def send(request, **kwargs):
        assert request.full_url == "https://api.resend.com/emails"
        attempts.append((request.get_header("Idempotency-key"), json.loads(request.data)))
        if len(attempts) == 1:
            raise HTTPError(request.full_url, 503, "Unavailable", {}, None)
        return BytesIO(b'{"id":"request_notification_test"}')

    monkeypatch.setattr(source_http.OPENER, "open", send)
    email = "visitor@example.test"
    store.allow_workspace_email("approved@example.test")

    def submit(address, source=None):
        return pilot_client.post("/internal/invite-requests", json={"email": address, "source": source}).status_code

    for already_admitted in ("alice@example.test", "approved@example.test"):
        assert submit(already_admitted) == 201
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(submit, (email, " Visitor@Example.test "), (None, "reddit"))) == [201, 201]
    assert attempts == []

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(worker.deliver_invite_request_email, ["user_alice", "user_alice"]))
    [(key, message)] = attempts
    assert key and message["to"] == ["alice@example.test"]
    assert email in message["text"] and "https://rolewatch.example/admin" in message["text"]
    [saved] = pilot_client.get("/api/admin/workspaces", headers=admin).json()["invite_requests"]
    assert (saved["email"], saved["source"]) == (email, "reddit")

    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_control.invite_requests SET notification_retry_at=now() WHERE email=%s", (email,))
    worker.deliver_invite_request_email("user_alice")
    worker.deliver_invite_request_email("user_alice")
    assert attempts == [(key, message)] * 2


def test_first_finished_search_with_matches_emails_once_in_the_user_language(pilot_client, token, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "test-key")
    monkeypatch.setenv("ROLEWATCH_INVITE_FROM_EMAIL", "invites@rolewatch.example")
    monkeypatch.setenv("ROLEWATCH_AUTH_CALLBACK_URL", "https://rolewatch.example/auth/callback")
    store.allow_workspace_email("alice@example.test")
    assert pilot_client.get("/api/session", headers={**token(), "x-rolewatch-locale": "es"}).status_code == 200
    attempts = []

    def send(request, **kwargs):
        attempts.append((request.get_header("Idempotency-key"), json.loads(request.data)))
        if len(attempts) == 1:
            raise HTTPError(request.full_url, 503, "Unavailable", {}, None)
        if len(attempts) in (3, 4):
            name = "concurrent_idempotent_requests" if len(attempts) == 3 else "invalid_idempotent_request"
            raise HTTPError(request.full_url, 409, "Conflict", {}, BytesIO(json.dumps({"name": name}).encode()))
        return BytesIO(b'{"id":"first_matches_test"}')

    monkeypatch.setattr(source_http.OPENER, "open", send)

    def finish_search(*, match):
        with store.db() as conn:
            run_id = store.enqueue_run(conn, "search")
            if match:
                job_id = f"job-{run_id}"
                conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                    VALUES (%s,'Engineer','Example','https://example.test/job',%s,'{}')""", (job_id, job_id))
                conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES (%s,'web')", (job_id,))
                conn.execute("""INSERT INTO assessments(version,job_id,run_id,state,input,result)
                    VALUES (%s,%s,%s,'complete','{}','{"outcome":"strong"}')""", (job_id, job_id, run_id))
            screening_runs.settle_run(conn, run_id, collected=True)

    def email_state():
        with store.db(control=True) as conn:
            return conn.execute("""SELECT first_matches_email_due_at IS NOT NULL AS due,
                first_matches_emailed_at IS NOT NULL AS emailed FROM rolewatch_control.workspaces
                WHERE auth_subject='user_alice'""").fetchone()

    with store.bind_workspace(store.workspace_id_for_subject("user_alice")):
        finish_search(match=False)
        assert email_state() == {"due": False, "emailed": False}
        finish_search(match=True)
        worker.deliver_first_matches_email()
        assert email_state() == {"due": True, "emailed": False}
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_control.workspaces SET first_matches_email_retry_at=now()")
        worker.deliver_first_matches_email()
        assert email_state() == {"due": False, "emailed": True}
        finish_search(match=True)
        worker.deliver_first_matches_email()
        # An in-flight conflict retries. Once Resend reports the key used, a retry in a new language counts as sent.
        with store.db(control=True) as conn:
            conn.execute("""UPDATE rolewatch_control.workspaces
                SET first_matches_email_due_at=now(),first_matches_email_retry_at=NULL,first_matches_emailed_at=NULL,
                    locale='pt-BR'""")
        worker.deliver_first_matches_email()
        assert email_state() == {"due": True, "emailed": False}
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_control.workspaces SET first_matches_email_retry_at=now()")
        worker.deliver_first_matches_email()
        assert email_state() == {"due": False, "emailed": True}

    (key, _), (retry_key, message), *changed = attempts
    assert key and retry_key == key and [changed_key for changed_key, _ in changed] == [key, key]
    assert message["to"] == ["alice@example.test"]
    assert message["subject"] == "Tus primeras vacantes en Rolewatch están listas"
    assert "https://rolewatch.example/inbox" in message["text"] and 'lang="es"' in message["html"]


def test_stops_email_the_admin_right_away_or_in_the_daily_summary(pilot_client, token, hosted_worker_email, monkeypatch):
    for state, value in (("_seen", set()), ("_next_watch", 0.0), ("_retries", {})):
        monkeypatch.setattr(stops, state, value)
    monkeypatch.setenv("SOURCE_DISCOVERY_DAILY_USD", "1.50")
    store.allow_workspace_email("alice@example.test")
    assert pilot_client.get("/api/session", headers=token()).status_code == 200
    alice = store.workspace_id_for_subject("user_alice")
    sent, keys, tick = [], [], 0.0
    monkeypatch.setattr(stops, "monotonic", lambda: tick)

    def send(request, **kwargs):
        keys.append(request.get_header("Idempotency-key"))
        if len(keys) in {1, 4}:  # Resend may accept a send whose response is lost.
            raise HTTPError(request.full_url, 503, "Unavailable", {}, None)
        sent.append(json.loads(request.data))
        return BytesIO(b'{"id":"stop_alert_test"}')

    monkeypatch.setattr(source_http.OPENER, "open", send)
    with stops.recording():
        # A billing refusal stops everyone, wherever it shows up. An account's own limit waits for the summary.
        with context(workspace_id=str(alice)):
            event("stage_completed", level="error", reason="exa_billing")
            with store.bind_workspace(alice):
                PaidUsageLimit("This workspace reached its daily exa call limit.", None, reason="account_exa")
            event("location_unread", level="warn", reason="JTC Summit")
        event("location_unread", level="warn", reason="JTC Summit")
        event("location_unread", level="warn", reason="Harbour Campus")
        event("stage_completed", level="error", reason="exa_billing")
        event("provider_failed", level="warn", provider="workday", reason="rate_limited")
        event("stage_completed", level="error", reason="parsing_failed")
    stops.record("location_unread", "JTC Summit", day=datetime.now(UTC).date() - timedelta(days=1))
    with store.db(control=True) as conn:
        # Bob's email has waited two hours, though its last failed attempt set a retry.
        conn.execute("""INSERT INTO rolewatch_control.workspaces
                            (id,auth_subject,email,first_matches_email_due_at,first_matches_email_retry_at)
                        VALUES (gen_random_uuid(),'user_bob','bob@example.test',now()-interval '2 hours',
                                now()+interval '5 minutes')""")
        # A crawl finished hours ago and nothing was read since. Today's discovery ran.
        conn.execute("""INSERT INTO rolewatch_index.crawl_runs (slot,state,finished_at,summary)
                        VALUES (now(),'complete',now()-interval '3 hours','{"description_facts":{"unread":0}}')""")
        conn.execute("INSERT INTO rolewatch_index.harvests (crawl) VALUES (%s)",
                     (f"discovery-{datetime.now(UTC).date().isoformat()}",))
        # A Workday site the daily dataset leaves out has gone two days without a complete read.
        conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin,created_at)
                        VALUES ('workday','https://t.wd1.myworkdayjobs.com/wday/cxs/t/Careers/jobs','T','harvest',
                                now()-interval '2 days')""")
        # A slow site has gone three days without a complete read.
        conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin,created_at)
                        VALUES ('icims','https://careers-x.icims.com/jobs','X','harvest',now()-interval '4 days')""")
        # The last closure audit is nine days old.
        conn.execute("""INSERT INTO rolewatch_index.coverage_scorecards (sample,scorecard,created_at)
                        VALUES ('closures','{}',now()-interval '9 days')""")
        # Embeddings spent $3 yesterday against a $1 median the week before; dedup stayed under a dollar.
        conn.execute("""INSERT INTO rolewatch_control.daily_budgets (workspace_id,day,budget,spent_dollars)
                        SELECT %s,(now() AT TIME ZONE 'UTC')::date-back,budget,
                               CASE WHEN back=1 THEN spent*3 ELSE spent END
                        FROM generate_series(1,8) back, (VALUES ('index_embedding',1),('index_dedup',0.3)) b(budget,spent)""",
                     (INDEX_WORKSPACE_ID,))
    # A backlog allowance left set after its last day.
    monkeypatch.setenv("INFERENCE_BACKLOG_USD", "10")
    monkeypatch.setenv("INFERENCE_BACKLOG_UNTIL", (datetime.now(UTC).date() - timedelta(days=1)).isoformat())
    # With every opening read, quiet reads are healthy.
    stops.watch()
    with store.db(control=True) as conn:
        assert conn.execute("SELECT FROM rolewatch_control.stops WHERE reason='index_reads_idle'").fetchone() is None
        conn.execute("""UPDATE rolewatch_index.crawl_runs SET summary='{"description_facts":{"unread":3}}'""")

    before_digest = datetime.combine(datetime.now(stops.ZONE).date(), time(7, 59), stops.ZONE)
    stops.deliver_alerts("user_alice", now=before_digest)
    # A stop arriving while the send waits to retry leaves the retried email, and its key, as they were.
    tick += stops.RETRY_SECONDS
    with stops.recording():
        event("index_crawl_failed", level="warn", reason="database_error")
    stops.deliver_alerts("user_alice", now=before_digest)
    stops.deliver_alerts("user_alice", now=before_digest)
    [urgent, later] = sent
    assert keys[0] == keys[1] != keys[2] and "(database_error)" in later["text"]
    assert urgent["to"] == ["alice@example.test"]
    assert urgent["subject"] == "Rolewatch stopped: A provider refused paid calls for billing"
    assert "(exa_billing)" in urgent["text"] and "(first_matches_email_overdue)" in urgent["text"]
    assert "(index_reads_idle)" in urgent["text"] and "source_discovery_idle" not in urgent["text"]
    assert "(slow_sites_unread)" in urgent["text"] and "(workday_sites_unread)" in urgent["text"]
    assert "(closure_audit_overdue)" in urgent["text"]
    assert "(spend_spike index_embedding)" in urgent["text"] and "index_dedup" not in urgent["text"]
    assert "(inference_backlog_ended)" in urgent["text"]
    assert "JTC Summit" not in urgent["text"] and "Harbour Campus" not in urgent["text"]
    assert "account_exa" not in urgent["text"] and "rate_limited" not in urgent["text"]

    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_control.stops SET first_at=first_at-interval '1 day'")
    stops.deliver_alerts("user_alice", now=before_digest.replace(hour=8, minute=0))
    stops.record("worker_pass_failed", "synthetic_failure")
    stops.deliver_alerts("user_alice", now=before_digest.replace(hour=8, minute=1))
    assert "(synthetic_failure)" in sent[-1]["text"] and len(keys) == 5
    tick += stops.RETRY_SECONDS
    next_day = before_digest + timedelta(days=1)
    stops.record("location_unread", "New campus")
    stops.deliver_alerts("user_alice", now=next_day)
    assert len(keys) == 5
    stops.deliver_alerts("user_alice", now=next_day.replace(hour=8, minute=0))
    [_, _, _, summary] = sent
    assert keys[3] == keys[5] != keys[4]
    assert summary["subject"] == "Rolewatch stops summary: 5 since the last one"
    assert "(JTC Summit): 2x" in summary["text"] and "(Harbour Campus): 1x" in summary["text"]
    assert "(account_exa, 1 accounts: alice@example.test): 1x" in summary["text"]
    assert "(workday rate_limited): 1x" in summary["text"]
    # Urgent stops are emailed right away and never listed in the summary.
    assert "workday_sites_unread" not in summary["text"] and "exa_billing" not in summary["text"]


def test_invitation_email_can_be_resent_and_canceled(pilot_client, token, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    monkeypatch.setenv("RESEND_API_KEY", "test-key")
    monkeypatch.setenv("ROLEWATCH_INVITE_FROM_EMAIL", "invites@example.test")
    monkeypatch.setenv("ROLEWATCH_AUTH_CALLBACK_URL", "https://rolewatch.example.test/auth/callback")
    store.allow_workspace_email("alice@example.test")
    admin = token()
    email = "new.user@example.test"
    approval = {"email": email, "send_email": True}
    base_path = "/api/admin/invitations"
    approve_path, email_path, cancel_path = (f"{base_path}/{action}" for action in ("approve", "email", "cancel"))
    overview = "/api/admin/workspaces"
    attempts = []

    def send(request, *, timeout):
        assert request.full_url == "https://api.resend.com/emails"
        assert request.get_method() == "POST"
        assert request.get_header("Authorization") == "Bearer test-key"
        payload = json.loads(request.data)
        assert payload["from"] == "Rolewatch <invites@example.test>"
        assert payload["to"] == [email]
        assert payload["subject"] == "Your Rolewatch invite is here"
        assert ">Let’s find your next role</h1>" in payload["html"]
        signup = "https://rolewatch.example.test/auth/start?mode=sign-up"
        assert f'href="{signup}"' in payload["html"]
        assert ">Accept invite</a>" in payload["html"]
        assert f"Accept invite\n{signup}" in payload["text"]
        logo = payload["attachments"][0]
        assert 'src="cid:rolewatch-logo"' in payload["html"]
        assert logo["content_id"] == "rolewatch-logo"
        assert base64.b64decode(logo["content"]).startswith(b"\x89PNG\r\n\x1a\n")
        attempts.append(request.get_header("Idempotency-key"))
        with store.db(control=True) as conn:
            assert conn.execute("SELECT 1 FROM rolewatch_control.invitations WHERE email=%s", (email,)).fetchone()
        if len(attempts) in (1, 3):
            raise HTTPError(request.full_url, 503, "Unavailable", {}, None)
        return BytesIO(b'{"id":"invitation_test"}')

    monkeypatch.setattr(source_http.OPENER, "open", send)
    assert pilot_client.post("/internal/invite-requests", json={"email": email}).status_code == 201
    failed = pilot_client.post(approve_path, headers=admin, json=approval).json()
    assert failed == {"email": email, "status": "ready", "email_sent": False}
    saved = pilot_client.get(overview, headers=admin).json()
    assert saved["invite_requests"] == []
    (pending,) = saved["invitations"]
    assert pending["email"] == email and pending["email_sent_at"] is None
    pending_send = {"email": email, "approved_at": pending["approved_at"]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        sent = list(pool.map(lambda _: pilot_client.post(email_path, headers=admin, json=pending_send).json(), range(2)))
    assert sent == [{"email": email, "status": "ready", "email_sent": True}] * 2
    assert len(attempts) == 2 and attempts[0] and attempts[0] == attempts[1]
    saved = pilot_client.get(overview, headers=admin).json()
    first_sent_at = saved["invitations"][0]["email_sent_at"]
    resend = {**pending_send, "resend_if_sent_at": first_sent_at}
    assert pilot_client.post(email_path, headers=admin, json=resend).json()["email_sent"] is False
    assert pilot_client.get(overview, headers=admin).json()["invitations"][0]["email_sent_at"] == first_sent_at
    with ThreadPoolExecutor(max_workers=2) as pool:
        resent = list(pool.map(lambda _: pilot_client.post(email_path, headers=admin, json=resend).json(), range(2)))
    assert resent == sent
    assert len(attempts) == 4 and attempts[2] == attempts[3] and attempts[0] != attempts[2]
    newcomer = token("user_new", email)
    member = token("user_member", "member@example.test")
    store.allow_workspace_email("member@example.test")
    assert pilot_client.get("/api/session", headers=member).status_code == 200
    cancellation = {**pending_send, "email": email.upper()}
    assert pilot_client.post(cancel_path, json=cancellation).status_code == 401
    assert pilot_client.post(cancel_path, headers=member, json=cancellation).status_code == 403
    assert pilot_client.post(cancel_path, headers=admin, json=cancellation).json() == {"canceled": True}
    saved = pilot_client.get(overview, headers=admin).json()
    assert saved["invitations"] == []
    assert [request["email"] for request in saved["invite_requests"]] == [email]
    for action in (pending_send, resend):
        assert pilot_client.post(email_path, headers=admin, json=action).status_code == 404
    assert pilot_client.post(base_path, headers=admin, json=approval).status_code == 404
    assert pilot_client.get("/api/session", headers=newcomer).status_code == 403
    assert len(attempts) == 4

    assert pilot_client.post(approve_path, headers=admin, json=approval).json()["email_sent"] is True
    assert pilot_client.post(cancel_path, headers=admin, json=cancellation).status_code == 404
    assert pilot_client.post(email_path, headers=admin, json=resend).status_code == 404
    assert len(attempts) == 5 and attempts[-1] not in attempts[:4]
    assert pilot_client.get("/api/session", headers=newcomer).status_code == 200
    assert pilot_client.post(cancel_path, headers=admin, json=cancellation).status_code == 404
    assert pilot_client.post(email_path, headers=admin, json=resend).status_code == 404
    assert len(attempts) == 5


def test_only_admin_can_decline_a_pending_invite_request(pilot_client, token, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    for email in ("alice@example.test", "bob@example.test", "approved@example.test"):
        store.allow_workspace_email(email)
    admin, member = token(), token("user_bob", "bob@example.test")
    request_path = "/internal/invite-requests"
    decline = "/api/admin/invite-requests/decline"
    request = {"email": "  New.User@Example.test  "}
    assert pilot_client.post(request_path, json=request).status_code == 201
    assert pilot_client.post(decline, json=request).status_code == 401
    assert pilot_client.post(decline, headers=member, json=request).status_code == 403
    approved = {"email": "approved@example.test"}
    assert pilot_client.post(request_path, json=approved).status_code == 201
    assert pilot_client.post(decline, headers=admin, json=approved).status_code == 404
    for _ in range(2):
        assert pilot_client.post(decline, headers=admin, json=request).status_code == 200

    assert pilot_client.post(request_path, json=request).status_code == 201
    saved = pilot_client.get("/api/admin/workspaces", headers=admin).json()
    assert saved["invite_requests"] == []
    assert [row["email"] for row in saved["invitations"]] == [approved["email"]]
    assert pilot_client.get("/api/session", headers=token("user_new", "new.user@example.test")).status_code == 403


def test_admin_lists_a_recipient_once_during_first_sign_in(pilot_client, token, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    alice, bob = token(), token("user_bob", "bob@example.test")
    store.allow_workspace_email("alice@example.test")
    store.allow_workspace_email("bob@example.test")
    assert pilot_client.get("/api/session", headers=alice).status_code == 200

    snapshot, signed_in = Event(), Event()

    @contextmanager
    def observe_db(**kwargs):
        with store.db(**kwargs) as conn:
            if not kwargs.get("read_snapshot"):
                yield conn
                return

            def execute(*args, **params):
                cursor = conn.execute(*args, **params)
                if not snapshot.is_set():
                    snapshot.set()
                    assert signed_in.wait(5)
                return cursor

            yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(api, "db", observe_db)
    with ThreadPoolExecutor(max_workers=1) as pool:
        report = pool.submit(pilot_client.get, "/api/admin/workspaces", headers=alice)
        try:
            assert snapshot.wait(5)
            assert pilot_client.get("/api/session", headers=bob).status_code == 200
        finally:
            signed_in.set()

    data = report.result().json()
    assert [row["email"] for row in data["invitations"]] == ["bob@example.test"]
    assert [workspace["email"] for workspace in data["workspaces"]] == ["alice@example.test"]


def test_admin_shows_workspace_outcomes_and_ignores_polling(pilot_client, token, monkeypatch):
    alice, bob = token(), token("user_bob", "bob@example.test")
    path = "/api/admin/workspaces"
    assert pilot_client.get(path).status_code == 401
    for email, headers in (("alice@example.test", alice), ("bob@example.test", bob)):
        store.allow_workspace_email(email)
        assert pilot_client.get("/api/session", headers=headers).status_code == 200
    assert pilot_client.get(path, headers=alice).status_code == 403
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    assert pilot_client.get(path, headers=token("user_bob")).status_code == 403
    bob = token("user_bob", "bob-updated@example.test")
    assert pilot_client.get("/api/session", headers=bob).status_code == 200

    with store.bind_workspace(store.workspace_id_for_subject("user_alice")), store.db() as conn:
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
            VALUES ('clicked-job','Untouched listing','Example','https://example.test/clicked','v1','{}')""")
    workspace_id = store.workspace_id_for_subject("user_bob")
    skipped_version = "d" * 64
    with store.bind_workspace(workspace_id), store.db() as conn:
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
            VALUES ('private-job','Private title','Example','https://example.test/job','v1','{}','Not applied yet'),
                   ('imported-job','Imported title','Example','https://example.test/imported','v2','{}','Stage unknown'),
                   ('clicked-job','Clicked title','Example','https://example.test/clicked','v3','{}','Not applied yet'),
                   ('skipped-job','Skipped title','Example','https://example.test/skipped',%s,'{}','Not applied yet')""",
                     (skipped_version,))
        first = store.enqueue_run(conn, "search")
        conn.execute("UPDATE runs SET state='partial', created_at='2026-01-01' WHERE id=%s", (first,))
        queued = store.enqueue_run(conn, "search")
        conn.execute("""INSERT INTO assessments(version,job_id,run_id,state,input,result)
              VALUES ('v1','private-job',%s,'complete','{}',%s)""",
                     (first, Jsonb({'outcome': 'plausible'})))
    for job_id in ("private-job", "clicked-job", "clicked-job", "skipped-job"):
        assert pilot_client.patch(f"/api/jobs/{job_id}/posting-click", headers=bob, json={"action": "open"}).status_code == 200
    assert pilot_client.patch("/api/jobs/private-job/application", headers=bob, json={"status": "Submitted"}).status_code == 200
    assert pilot_client.post("/api/jobs/skipped-job/skip", headers=bob, json={"version": skipped_version}).status_code == 200
    rows = {row["auth_subject"]: row for row in pilot_client.get(path, headers=alice).json()["workspaces"]}
    assert (rows["user_alice"]["opened_posts"], rows["user_alice"]["applications"], rows["user_alice"]["skipped"]) == (0, 0, 0)
    assert rows["user_alice"]["matches"] == 0
    row = rows["user_bob"]
    assert row["email"] == "bob-updated@example.test"
    assert row["joined_at"] < row["last_activity_at"]
    assert (row["opened_posts"], row["applications"], row["skipped"]) == (3, 2, 1)
    assert row["matches"] == 1
    assert "Private title" not in str(rows)
    assert pilot_client.get("/api/matching", headers=bob).status_code == 200
    # The pipeline lists passes of the last two days and every open one, however old; only the admin sees it or
    # cancels one.
    refresh_index()
    with store.bind_workspace(workspace_id), store.db() as conn:
        conn.execute("UPDATE runs SET created_at='2026-01-02' WHERE id=%s", (queued,))
    monkeypatch.setattr(api, "ADMIN_ROWS", 0)
    crawls = pilot_client.get("/api/admin/crawls", headers=alice).json()
    assert crawls["index"]["open_openings"] == 0
    crawl, = crawls["crawls"]
    assert (crawl["scope"], crawl["state"], crawl["sources"], crawl["read"], crawl["failures"]) == ("boards", "complete", 38, 0, [])
    passes = pilot_client.get("/api/admin/match-passes", headers=alice).json()["match_runs"]
    run, = [run for run in passes if run["workspace_id"] == str(workspace_id)]
    assert (run["id"], run["state"], run["email"], run["total"]) == (str(queued), "queued", "bob-updated@example.test", 0)
    cancel = f"/api/admin/workspaces/{workspace_id}/runs/{queued}/cancel"
    for listing in ("/api/admin/crawls", "/api/admin/match-passes"):
        assert pilot_client.get(listing, headers=bob).status_code == 403
    assert pilot_client.post(cancel, headers=bob).status_code == 403
    assert pilot_client.post(cancel, headers=alice).status_code == 200
    assert pilot_client.post(f"/api/admin/workspaces/{workspace_id}/runs/{first}/cancel", headers=alice).status_code == 409
    with store.bind_workspace(workspace_id), store.db() as conn:
        assert conn.execute("SELECT state FROM runs WHERE id=%s", (queued,)).fetchone()["state"] == "cancelled"
    assert not pilot_client.get("/api/session/access", headers=bob).json()["is_admin"]
    assert pilot_client.get("/api/session/access", headers=alice).json()["is_admin"]
    after = pilot_client.get(path, headers=alice).json()["workspaces"]
    # Reading changes nothing, except that a page load's access check counts as activity.
    later = next(item for item in after if item["auth_subject"] == "user_bob")
    assert later.pop("last_activity_at") > row.pop("last_activity_at")
    assert later == row

    assert pilot_client.post("/api/jobs/skipped-job/restore", headers=bob, json={"version": skipped_version}).status_code == 200
    after = pilot_client.get(path, headers=alice).json()["workspaces"]
    restored = next(item for item in after if item["auth_subject"] == "user_bob")
    assert (restored["opened_posts"], restored["skipped"]) == (3, 0)


def test_provider_usage_shares_the_rollback_transaction(conn):
    call = reserve_call("openai", Decimal("0.05"))
    record_usage(call, input_tokens=12)
    usage = conn.execute("""SELECT calls,input_tokens FROM rolewatch_control.provider_usage
        WHERE workspace_id=%s AND provider='openai'""", (LOCAL_WORKSPACE_ID,)).fetchone()
    assert usage == {"calls": 1, "input_tokens": 12}
    with store.db() as observer:
        assert observer.execute("SELECT 1 FROM rolewatch_control.provider_usage").fetchone() is None


@pytest.mark.parametrize(("budget", "scheduled", "requests"), [
    ("index_facts", False, ["budgeted_flex"]),  # Index work nobody waits on.
    ("shared_reads", False, ["budgeted"]),  # A read for someone's screening.
    ("shared_reads", True, ["budgeted_flex"]),  # The same read during a scheduled refresh.
    ("index_facts", "no capacity", ["budgeted_flex", "budgeted"]),
])
def test_openai_honors_completion_limit_on_the_tier_its_wait_allows(disposable_database, budget, scheduled, requests):
    asked = []

    def invoke(_messages, *, config):
        asked.append(config["configurable"]["rolewatch_openai_request"])
        if scheduled == "no capacity" and len(asked) == 1:
            response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
            raise APIStatusError("Resource unavailable", response=response, body={"code": "resource_unavailable"})
        return "facts"

    with (store.bind_workspace(INDEX_WORKSPACE_ID), daily_budget(budget, Decimal(1)),
          background_work(scheduled is True)):
        assert invoke_openai(SimpleNamespace(invoke=invoke), "Read facts.", "A posting", step="description_facts") == "facts"
    assert asked == requests


def test_openai_usage_is_priced_at_the_requested_model_whatever_the_route_names_it(conn, capsys):
    # The AI Gateway reports Luna as openai/gpt-6-luna; a reply named any other way still costs Luna's rates.
    tokens = {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200,
              "input_token_details": {"flex_cache_read": 500, "flex": 500}, "output_token_details": {"flex": 200}}
    model = paid_usage._StructuredOpenAI(OPENAI_MODEL, paid_usage.BaseModel, "Reply.", 35, False, None,
                                         paid_usage.OPENAI_OUTPUT_TOKEN_LIMIT)
    model.__dict__["runnable"] = FakeMessagesListChatModel(responses=[
        AIMessage(content="", response_metadata={"model_name": "gateway/luna-latest"}, usage_metadata=tokens)])
    invoke_openai(model, "Reply.", "test", step="screening_assessment")
    settled = conn.execute("""SELECT reserved_dollars,unreported_dollars,estimated_dollars
        FROM rolewatch_control.provider_usage""").fetchone()
    # Flex halves Luna's rates: (500 * $0.10 + 500 * $0.01 + 200 * $0.50) / 1M / 2.
    assert settled == {"reserved_dollars": 0, "unreported_dollars": 0, "estimated_dollars": Decimal("0.0000775")}
    assert "provider_usage_unpriced" not in capsys.readouterr().out


def test_local_provider_usage_is_metered_without_monthly_cap(conn, monkeypatch, exa_transport, capsys):
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    model = FakeMessagesListChatModel(responses=[
        AIMessage(content="Example", response_metadata={"model_name": "gpt-6-luna"},
                  usage_metadata={"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200}),
    ])
    exa_transport.body = b'{"results":[],"costDollars":{"total":3.00}}'
    assert exa_client.post("search", {"query": "private job search"}, step="source_discovery_search")["results"] == []
    assert exa_client.post("search", {"query": "private job search"}, step="source_discovery_search")["results"] == []
    invoke_openai(model, "Test prompt", "test", step="screening_assessment")
    usage = conn.execute("""
        SELECT provider, calls, estimated_dollars, input_tokens, output_tokens, reserved_dollars
        FROM rolewatch_control.provider_usage WHERE workspace_id=%s ORDER BY provider
    """, (LOCAL_WORKSPACE_ID,)).fetchall()
    assert usage == [
        {"provider": "exa", "calls": 2, "estimated_dollars": Decimal("6"), "input_tokens": 0,
         "output_tokens": 0, "reserved_dollars": 0},
        {"provider": "openai", "calls": 1, "estimated_dollars": Decimal("0.0002"), "input_tokens": 1000,
         "output_tokens": 200, "reserved_dollars": 0},
    ]
    assert "private job search" not in capsys.readouterr().out

    monkeypatch.setenv("INFERENCE_DAILY_USD", "6.001")  # Today's $6.0002 leaves no room for a $0.007 search.
    with pytest.raises(exa_client.ExaError) as limited:
        exa_client.post("search", {"query": "A third search"}, step="source_discovery_search")
    assert limited.value.__cause__.reason == INFERENCE_CEILING
    assert len(exa_transport.requests) == 2


def test_an_exa_refusal_releases_its_budget_reservation(conn, monkeypatch, exa_transport):
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    exa_transport.error = HTTPError("https://api.exa.ai/search", 402, "Payment Required", {}, None)
    with daily_budget("source_discovery", Decimal("1")), pytest.raises(exa_client.ExaError):
        exa_client.post("search", {"query": "private job search"}, step="source_discovery_search")
    budget, = conn.execute("""SELECT reserved_dollars, spent_dollars FROM rolewatch_control.daily_budgets
        WHERE workspace_id=%s""", (LOCAL_WORKSPACE_ID,)).fetchall()
    assert (budget["reserved_dollars"], budget["spent_dollars"]) == (0, 0)


@pytest.mark.parametrize("provider", ["openai", "embedding"])
def test_an_openai_error_response_settles_at_nothing(conn, monkeypatch, provider):
    # OpenAI bills no error response, so an outage's retries leave the shared ceiling as it was.
    response = httpx.Response(500, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
    refusal = Mock(side_effect=APIStatusError("Server error", response=response, body=None))
    with pytest.raises(APIStatusError):
        if provider == "openai":
            invoke_openai(SimpleNamespace(invoke=refusal), "Test prompt", "test", step="screening_assessment")
        else:
            monkeypatch.setattr(paid_usage, "OpenAI", lambda **_: SimpleNamespace(embeddings=SimpleNamespace(create=refusal)))
            paid_usage.invoke_embedding("text-embedding-3-small", ["A posting"], dimensions=8, step="index_embedding")
    assert conn.execute("""SELECT reserved_dollars,unreported_dollars,estimated_dollars
        FROM rolewatch_control.provider_usage""").fetchone() == {
        "reserved_dollars": 0, "unreported_dollars": 0, "estimated_dollars": 0}


def test_the_inference_ceiling_is_shared_and_admin_shows_reported_usage(
    pilot_client, token, monkeypatch, exa_transport, capsys,
):
    model_name, expected_cost = "gpt-6-luna", 0.00253
    alice, bob = token(), token("user_bob", "bob@example.test")
    for email, headers in (("alice@example.test", alice), ("bob@example.test", bob)):
        store.allow_workspace_email(email)
        assert pilot_client.get("/api/session", headers=headers).status_code == 200
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    # Room for Alice's model call and one $0.007 search, not two, nor Bob's model call after it.
    monkeypatch.setenv("INFERENCE_DAILY_USD", str(expected_cost + 0.010))
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    model = FakeMessagesListChatModel(responses=[
        AIMessage(content="Example", response_metadata={"model_name": model_name},
                  usage_metadata={"input_tokens": 12_000, "output_tokens": 4_000, "total_tokens": 16_000,
                                  "input_token_details": {"cache_read": 8_000, "cache_creation": 2_000}}),
    ])
    exa_transport.body = b'{"results":[],"costDollars":{"total":0.005}}'

    alice_id = store.workspace_id_for_subject("user_alice")
    bob_id = store.workspace_id_for_subject("user_bob")
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_control.provider_usage (workspace_id,day,provider,calls,input_tokens)
            VALUES (%s, '2026-01-01', 'openai', 1, 1000)""", (bob_id,))
        conn.execute("""INSERT INTO rolewatch_control.provider_usage
            (workspace_id,day,provider,calls,estimated_dollars)
            VALUES (%s, '2026-01-01', 'openai', 1, 3.00)""", (alice_id,))
    with store.bind_workspace(alice_id):
        invoke_openai(model, "Test prompt", "test", step="screening_assessment")
    usage, = [event for event in map(json.loads, capsys.readouterr().out.splitlines())
              if event["message"] == "openai_input_usage"]
    assert (usage["workspace_id"], usage["input_tokens"], usage["cache_read_tokens"], usage["cache_write_tokens"]) == (
        str(alice_id), 12_000, 8_000, 2_000,
    )
    assert usage["step"] == "screening_assessment"
    assert usage["output_tokens"] == 4_000 and usage["cost_usd"] == expected_cost

    def search(workspace_id):
        with store.bind_workspace(workspace_id):
            try:
                exa_client.post("search", {}, step="source_discovery_search")
                return True
            except exa_client.ExaError as exc:
                assert exc.stop and isinstance(exc.__cause__, PaidUsageLimit)
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        allowed = dict(zip((alice_id, bob_id), pool.map(search, (alice_id, bob_id))))
    assert sum(allowed.values()) == len(exa_transport.requests) == 1
    with store.bind_workspace(bob_id), pytest.raises(PaidUsageLimit) as error:
        invoke_openai(model, "Test prompt", "test", step="screening_assessment")
    assert (error.value.reason, error.value.retry_at > datetime.now(UTC)) == (INFERENCE_CEILING, True)

    admin = pilot_client.get("/api/admin/workspaces", headers=alice).json()
    assert admin["spend"] == {"today": pytest.approx(expected_cost + 0.005), "ceiling": pytest.approx(expected_cost + 0.010),
                              "background": 0, "background_ceiling": pytest.approx((expected_cost + 0.010) * 0.75)}
    rows = {row["auth_subject"]: row for row in admin["workspaces"]}
    assert [(row["openai_calls"], row["input_tokens"], row["output_tokens"])
            for row in (rows["user_alice"], rows["user_bob"])] == [(2, 12_000, 4_000), (1, 1_000, 0)]
    assert rows["user_alice"]["openai_estimated_dollars"] == pytest.approx(3 + expected_cost)
    assert rows["user_bob"]["openai_estimated_dollars"] is None
    for workspace_id, row in zip((alice_id, bob_id), (rows["user_alice"], rows["user_bob"])):
        assert row["exa_calls"] == int(allowed[workspace_id])
        assert row["exa_estimated_dollars"] == (0.005 if allowed[workspace_id] else None)


def test_monthly_budget_counts_this_months_reported_and_unreported_calls(pilot_client, token, monkeypatch,
                                                                          exa_transport):
    headers = token()
    store.allow_workspace_email("alice@example.test")
    assert pilot_client.get("/api/session", headers=headers).status_code == 200
    workspace = store.workspace_id_for_subject("user_alice")
    month = datetime.now(UTC).date().replace(day=1)
    since = max(month, MONTHLY_BUDGET_SINCE)
    with store.db(control=True) as conn:
        # Spend before this month, or before the monthly budget began, does not count.
        conn.execute("""INSERT INTO rolewatch_control.provider_usage
            (workspace_id,day,provider,calls,estimated_dollars)
            VALUES (%s,%s,'openai',1,%s), (%s,%s,'exa',1,0.20), (%s,%s,'openai',1,5)""",
                     (workspace, since, MONTHLY_PROVIDER_BUDGET - Decimal("0.25"), workspace, since,
                      workspace, since - timedelta(days=1)))

    def attempt(provider):
        with store.bind_workspace(workspace):
            try:
                return reserve_call(provider, Decimal("0.05"))
            except PaidUsageLimit as error:
                assert error.reason == "account_monthly_pending"
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted, = [call for call in pool.map(attempt, ("openai", "exa")) if call]
    with store.bind_workspace(workspace):
        record_usage(accepted, estimated_dollars=Decimal("0.028"))
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    exa_transport.body = b'{"results":[]}'
    with store.bind_workspace(workspace):
        exa_client.post("search", {"query": "Data roles", "numResults": 25}, step="source_discovery_search")  # Reserves the remaining $0.022, with no reported cost.
        with pytest.raises(PaidUsageLimit) as error:
            reserve_call("openai", Decimal("0.001"))
        assert error.value.reason == "account_monthly"
        # The account's screening waits for the next month instead of giving up.
        assert error.value.retry_at == datetime.combine((month + timedelta(days=32)).replace(day=1), time(), UTC)

    profile = {"facts": [{"id": "known", "text": "Built data pipelines"}], "languages": []}
    assert pilot_client.put("/api/profile", headers=headers, json=profile).status_code == 200

    def unexpected_model_call(*_args, **_kwargs):
        pytest.fail("Over-budget requests must stop before calling OpenAI")

    monkeypatch.setattr(resume, "structured_model", lambda *_args, **_kwargs: SimpleNamespace(invoke=unexpected_model_call))
    response = pilot_client.post("/api/profile/work-suggestions", headers=headers, json={"prompt": "Data roles"})
    assert response.status_code == 429
    assert f"${MONTHLY_PROVIDER_BUDGET} monthly provider budget" in response.json()["detail"]
    assert pilot_client.get("/api/profile", headers=headers).json()["facts"] == profile["facts"]


def test_a_shared_read_is_billed_to_the_index_and_keeps_the_share_background_work_leaves(
        pilot_client, token, monkeypatch):
    """A posting read saved for every account is the index's spend, never the account's own, and a user waits on it, so
    only the whole ceiling stops it."""
    store.allow_workspace_email("alice@example.test")
    assert pilot_client.get("/api/session", headers=token()).status_code == 200
    workspace = store.workspace_id_for_subject("user_alice")
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0.10")  # Background work would stop at $0.075.
    checked = []
    with store.bind_workspace(workspace), bind_provider_claim_check(checked.append):
        with shared_read():
            record_usage(reserve_call("openai", Decimal("0.06")), estimated_dollars=Decimal("0.01"))
        with shared_read():
            reserve_call("openai", Decimal("0.08"))
        with shared_read(), pytest.raises(PaidUsageLimit) as spent:
            reserve_call("openai", Decimal("0.05"))
    # The account's claim is still checked before each read.
    assert len(checked) == 3
    assert (spent.value.reason, spent.value.work_deferred) == (INFERENCE_CEILING, True)
    with store.db(control=True) as conn:
        usage = conn.execute("""SELECT workspace_id, calls, estimated_dollars FROM rolewatch_control.provider_usage
                                WHERE workspace_id IN (%s,%s)""", (workspace, INDEX_WORKSPACE_ID)).fetchall()
        budget = conn.execute("""SELECT spent_dollars FROM rolewatch_control.daily_budgets
                                 WHERE workspace_id=%s AND budget='shared_reads'""", (INDEX_WORKSPACE_ID,)).fetchone()
    assert usage == [{"workspace_id": INDEX_WORKSPACE_ID, "calls": 2, "estimated_dollars": Decimal("0.01")}]
    assert budget == {"spent_dollars": Decimal("0.01")}


def test_job_identity_matching_does_not_block_paid_reservations(disposable_database, monkeypatch, profile):
    store.migrate()
    store.allow_workspace_email("alice@example.test")
    workspace, _ = store.provision_workspace("user_alice", "alice@example.test")
    monkeypatch.setenv("DATABASE_URL", make_conninfo(store.database_url(), options="-clock_timeout=500ms"))

    with store.bind_workspace(workspace), store.db() as conn:
        run = store.enqueue_run(conn, "live")
        assert ingest_fixture(conn, POSTING, profile, run)[1]
        assert reserve_call("openai", Decimal("0.01"))


def test_admin_block_stops_api_and_worker_access_until_unblocked(pilot_client, token, monkeypatch):
    alice, bob = token(), token("user_bob", "bob@example.test")
    store.allow_workspace_email("alice@example.test")
    assert pilot_client.get("/api/session", headers=alice).status_code == 200
    with monkeypatch.context() as signup:
        signup.setenv("ROLEWATCH_INVITE_ONLY", "false")
        assert pilot_client.get("/api/session", headers=bob).status_code == 200
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    alice_id = store.workspace_id_for_subject("user_alice")
    bob_id = store.workspace_id_for_subject("user_bob")
    path = f"/api/admin/workspaces/{bob_id}"
    block = {"blocked": True, "reason": "  Pilot abuse  "}
    assert pilot_client.patch(path, headers=bob, json=block).status_code == 403
    assert pilot_client.patch(f"/api/admin/workspaces/{alice_id}", headers=alice, json=block).status_code == 409
    assert pilot_client.patch(path, headers=alice, json={**block, "reason": " "}).status_code == 422
    assert pilot_client.patch(path, headers=alice, json=block).json() == {"blocked": True}
    assert pilot_client.patch(path, headers=alice, json=block).status_code == 200
    assert pilot_client.get("/api/profile", headers=bob).status_code == 423
    assert pilot_client.get("/api/session", headers=bob).status_code == 423
    invitation = pilot_client.post("/api/admin/invitations/approve", headers=alice, json={"email": "bob@example.test"})
    assert invitation.json() == {"email": "bob@example.test", "status": "blocked", "workspace_id": str(bob_id)}

    with store.bind_workspace(bob_id), pytest.raises(store.WorkspaceBlocked):
        reserve_call("openai", Decimal("0.01"))

    for workspace_id in (alice_id, bob_id):
        with store.bind_workspace(workspace_id), store.db() as conn:
            store.enqueue_run(conn, "live")
    with store.db(control=True) as conn:
        assert screening_runs.claim_run(conn, uuid4())["workspace_id"] == alice_id
        assert screening_runs.claim_run(conn, uuid4()) is None

    rows = pilot_client.get("/api/admin/workspaces", headers=alice).json()["workspaces"]
    blocked = next(row for row in rows if row["auth_subject"] == "user_bob")
    assert blocked["blocked_at"]
    assert blocked["last_admin_action"]["reason"] == "Pilot abuse"
    assert pilot_client.patch(path, headers=alice, json={"blocked": False, "reason": "Reviewed"}).status_code == 200
    assert pilot_client.get("/api/profile", headers=bob).status_code == 200
    with store.bind_workspace(bob_id):
        assert reserve_call("openai", Decimal("0.01"))
    with store.db(control=True) as conn:
        assert conn.execute("SELECT 1 FROM rolewatch_control.invitations WHERE email='bob@example.test'").fetchone() is None
        actions = conn.execute("""SELECT blocked,reason,admin_subject FROM rolewatch_control.workspace_admin_actions
            WHERE workspace_id=%s ORDER BY id""", (bob_id,)).fetchall()
    assert actions == [
        {"blocked": True, "reason": "Pilot abuse", "admin_subject": "user_alice"},
        {"blocked": False, "reason": "Reviewed", "admin_subject": "user_alice"},
    ]


def test_old_policy_backfill_queues_shown_jobs_and_automatic_location_research_and_missing_skill_exclusions(
        workspace_database, capsys, monkeypatch, profile):
    """Results saved under an earlier policy are screened again, and stay in effect until the new result."""
    from rolewatch import pilot
    from rolewatch.queues import JOBS, SCREENED_OUT

    results = {
        "eligibility": {"outcome": "excluded", "screening_stage": "eligibility"},
        "assessment": {"outcome": "strong", "screening_stage": "assessment", "location_scope": "excluded"},
        "skill": {"outcome": "excluded", "screening_stage": "assessment", "location_scope": "eligible",
                  "preference_conflict": {"kind": "missing_skill"}},
        "funnel-skill": {"outcome": "excluded", "screening_stage": "fit", "screening_criterion": "missing_skills"},
        "funnel-location": {"outcome": "excluded", "screening_stage": "description_facts",
                            "screening_criterion": "residence", "location_scope": "excluded"},
        "funnel-research": {"outcome": "excluded", "screening_stage": "research_facts",
                            "screening_criterion": "employer_locations", "location_scope": "unknown"},
        "funnel-pay": {"outcome": "excluded", "screening_stage": "board_facts", "screening_criterion": "salary_minimum",
                       "location_scope": "unknown"},
        "kept": {"outcome": "strong", "screening_stage": "assessment", "location_scope": "eligible"},
        "duty": {"outcome": "excluded", "screening_stage": "assessment", "location_scope": "eligible",
                 "preference_conflict": {"kind": "required_duty"}},
        "declined": {"outcome": "excluded", "screening_stage": "eligibility", "reviewed_by_user": True},
        "current": {"outcome": "excluded", "screening_stage": "board_facts", "screening_criterion": "residence",
                    "location_scope": "excluded"},
    }
    postings = {key: {**POSTING, "key": f"fixture:backfill-{key}", "url": f"https://example.test/{key}"}
                for key in results}

    def save(conn, run_id, posting, result):
        assert store.version_posting(conn, posting, profile, run_id)
        conn.execute("""UPDATE assessments SET state='complete',result=%s
                        WHERE version=(SELECT current_version FROM jobs WHERE id=%s)""",
                     (Jsonb(result), store.posting_id(posting)))

    with store.db() as conn:
        with monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            run_id = store.enqueue_run(conn, "search")
            for key, posting in postings.items():
                if key in ("skill", "funnel-location"):
                    # Shown once, then screened out when the posting changed.
                    save(conn, run_id, {**posting, "description": "An earlier description."}, results["kept"])
                if key != "current":
                    save(conn, run_id, posting, results[key])
        save(conn, run_id, postings["current"], results["current"])
        record_presence(conn, "fixture", [store.posting_id(posting) for posting in postings.values()])
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (run_id,))

    pilot.rescreen_old_policy(apply=False)
    assert capsys.readouterr().out.splitlines() == [
        f"{LOCAL_WORKSPACE_ID}: 7 jobs", "7 jobs in 2 workspaces, no recent OpenAI usage to price it. Pass --apply to queue them."]
    with store.db() as conn:
        assert conn.execute("SELECT count(*) AS n FROM runs").fetchone()["n"] == 1

    pilot.rescreen_old_policy(apply=True)
    assert capsys.readouterr().out.splitlines()[0] == f"{LOCAL_WORKSPACE_ID}: 7 jobs queued"
    expected = ("assessment", "eligibility", "funnel-location", "funnel-research", "funnel-skill", "kept", "skill")
    with store.db() as conn:
        queued = conn.execute("""SELECT j.url FROM assessments a JOIN runs r ON r.id=a.run_id JOIN jobs j ON j.id=a.job_id
                                 WHERE r.kind='rescreen' AND a.state='queued' ORDER BY j.url""").fetchall()
        hidden = conn.execute(f"SELECT j.url {JOBS} WHERE {SCREENED_OUT} ORDER BY j.url").fetchall()
    assert [row["url"] for row in queued] == [postings[key]["url"] for key in expected]
    # The saved exclusions stay in effect while the new assessments wait.
    assert {postings[key]["url"] for key in (*expected, "funnel-pay", "duty", "current") if key != "kept"} == {
        row["url"] for row in hidden}
