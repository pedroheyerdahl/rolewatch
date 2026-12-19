import json
from concurrent.futures import CancelledError
from decimal import Decimal
from itertools import chain
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from openai import APIStatusError
from psycopg.errors import UntranslatableCharacter

from rolewatch import (
    ai_route, countries, description_facts, index_crawl, index_facts_batch, index_match, index_store, index_version, paid_usage, read_reuse,
    store,
)
from rolewatch import index_facts, index_text
from rolewatch.ai_steps import digests, reading_digests
from rolewatch.boards.facts import board_facts
from rolewatch.config import BACKGROUND_SHARE, INDEX_WORKSPACE_ID
from rolewatch.eligibility import Settings, check
from rolewatch.posting_facts import ApplicationRequirement, Claim, Fact, PostingFacts, merge
from tests.index_fixtures import BOARD, crawl, index_posting, index_rows, list_posting, listing


LOCATION_SILENT = description_facts.location_silent


@pytest.fixture
def facts_boards(boards, monkeypatch):
    monkeypatch.setattr(index_crawl, "model_configured", lambda: True)
    return boards


@pytest.fixture(autouse=True)
def background_ceiling(monkeypatch):
    monkeypatch.setenv("INFERENCE_DAILY_USD", "4")  # Index work may hold $3 a day.


def ceiling_for_background(dollars):
    return str(Decimal(dollars) / BACKGROUND_SHARE)


def crawl_with_facts(hours=0):
    crawl(hours)
    assert not index_facts.poll_index_facts(select=True)


def test_description_facts_lease_recovers_without_releasing_another_worker(conn):
    conn.execute("SET LOCAL ROLE NONE")
    original, replacement = uuid4(), uuid4()
    assert index_store.claim_description_facts(conn, original)
    assert not index_store.claim_description_facts(conn, replacement)
    conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()")
    assert index_store.claim_description_facts(conn, replacement)
    index_store.release_description_facts(conn, original)
    assert not index_store.claim_description_facts(conn, original)


def fixture_location_reading(posting, silent):
    options = [] if posting["title"] in silent or "remote" not in posting["description"].lower() else [
        {"mode": "remote", "area_basis": "hiring", "area_quote": None, "zone_quote": None, "countries": [],
         "hiring_area": ["US", "BR"], "worksites": [], "attendance": None, "zone_words": None,
         "quote": posting["description"]}]
    if "labels" not in posting:
        for option in options:
            option["hiring_area"] = ["United States", "Brazil"]
            for field in ("area_basis", "zone_quote", "countries"):
                del option[field]
    return {"work_options": options}


@pytest.fixture
def location_batch(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")

    class Batch:
        terminal = False
        status = "completed"
        submitted = None
        on_submit = None
        silent = set()
        requests = ()
        response_details = {"cached_tokens": 20, "cache_write_tokens": 30}
        paired_reply_error = None

        def __enter__(self):
            self.files = SimpleNamespace(create=self.upload, content=self.outputs)
            self.responses = SimpleNamespace(input_tokens=SimpleNamespace(count=self.count_input))
            self.batches = SimpleNamespace(create=self.submit, retrieve=self.retrieve, list=lambda **_: [self.submitted])
            return self

        def __exit__(self, *_):
            pass

        def with_options(self, *, max_retries):
            assert max_retries == 3
            return self

        def count_input(self, **body):
            assert set(body) == {"model", "input", "text", "reasoning", "truncation"}
            assert body["input"][0]["content"][0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
            return SimpleNamespace(input_tokens=100)

        def upload(self, *, file, purpose, **options):
            assert purpose == "batch"
            self.upload_options = options
            self.requests = [json.loads(line) for line in file[1].splitlines()]
            return SimpleNamespace(id="file-input")

        def submit(self, *, input_file_id, endpoint, completion_window, **kwargs):
            assert input_file_id == "file-input"
            assert endpoint == "/v1/responses" and completion_window == "24h"
            self.submitted = SimpleNamespace(id="batch-1", input_file_id=input_file_id)
            if self.on_submit:
                self.on_submit()
            return self.submitted

        def retrieve(self, batch_id):
            assert batch_id == "batch-1"
            return SimpleNamespace(status=self.status if self.terminal else "in_progress",
                                   output_file_id="file-output" if self.status == "completed" else None,
                                   error_file_id=None)

        def outputs(self, file_id):
            assert file_id == "file-output"
            rows = []
            for item in reversed(self.requests):
                body = item["body"]
                posting = json.loads(body["input"][1]["content"])
                if isinstance(posting, list):
                    readings = [{"id": entry["id"], **fixture_location_reading(entry, self.silent)} for entry in reversed(posting)]
                    if self.paired_reply_error == "duplicate":
                        readings[1]["id"] = readings[0]["id"]
                    elif self.paired_reply_error == "missing":
                        readings.pop()
                    elif self.paired_reply_error == "invalid":
                        del readings[1]["work_options"]
                    text = json.dumps({"postings": readings})
                else:
                    text = json.dumps(fixture_location_reading(posting, self.silent))
                completion = {"model": body["model"], "status": "completed",
                              "usage": {"input_tokens": 100, "output_tokens": 200,
                                        "input_tokens_details": self.response_details},
                              "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}
                rows.append(json.dumps({"custom_id": item["custom_id"], "response": {"body": completion}}))
            return SimpleNamespace(text="\n".join(rows))

    batch = Batch()
    monkeypatch.setattr(index_facts, "OpenAI", lambda **_: batch)
    # The fake batch stands in for the model on any text, so no description is silent here.
    monkeypatch.setattr(description_facts, "location_silent", lambda _posting: False)
    return batch


def test_index_facts_reuses_content_and_rereads_after_step_digest_changes(boards, location_batch, monkeypatch):
    title = "Same content across two postings"
    content = "Remote role. " + "X" * store.MAX_DESCRIPTION_CHARS
    boards.rows[BOARD] = [listing(i, title=title, content=content) for i in (1, 2)]
    location_batch.silent = {title}
    # Even provider I/O that needs a database transaction works with one pooled connection.
    location_batch.on_submit = lambda: index_rows("SELECT 1")
    with store.connection_pool(max_size=1) as pool, store.bind_connection_pool(pool):
        crawl_with_facts()
    request, = location_batch.requests
    assert json.loads(request["body"]["input"][1]["content"])["description"] == content[:store.MAX_DESCRIPTION_CHARS]
    assert not index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")
    # The submitted version moved to another opening during the provider call.
    with store.db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_index.description_batches SET
                        items=jsonb_set(items,ARRAY[%s,'0'],'-1')""", (request["custom_id"],))
    location_batch.terminal = True
    index_facts.run_index_facts()
    assert len(index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")) == 1
    crawl_with_facts(12)
    assert not index_rows("SELECT batch_id FROM rolewatch_index.description_batches")

    row, = index_rows("SELECT DISTINCT reading_digest,reading FROM rolewatch_index.saved_facts")
    assert (row["reading_digest"], row["reading"]) == (reading_digest(), {"work_options": []})

    # A change to grounding alone maps the saved reading again instead of buying it again.
    location_batch.upload = lambda **_: pytest.fail("Bought a read that a saved reading holds")
    monkeypatch.setattr("rolewatch.countries.REGIONS", {**countries.REGIONS, "eu": ["DE", "FR"]})
    crawl_with_facts(24)
    assert len(index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")) == 2
    del location_batch.upload

    monkeypatch.setattr(description_facts, "LOCATION_PROMPT", "location rules have changed")
    crawl_with_facts(36)
    index_facts.run_index_facts()
    assert len(index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")) == 3


@pytest.mark.parametrize("file_limit,first_reads", [(6000, 1), (9000, 2)], ids=["byte_limited", "paired"])
def test_a_billing_refusal_sends_the_batch_to_the_gateway_and_collects_it_there(
        boards, location_batch, monkeypatch, file_limit, first_reads):
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "gateway-key")
    monkeypatch.setattr(ai_route, "_gateway_until", 0.0)
    opened, created, attempts = [], location_batch.submit, []
    monkeypatch.setattr(index_facts, "OpenAI", lambda **options: (opened.append(options), location_batch)[1])

    def submit(**options):
        attempts.append(options)
        if len(attempts) == 1:
            response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/batches"))
            raise APIStatusError("You have no credits remaining.", response=response, body={"code": "insufficient_quota"})
        return created(**options)

    monkeypatch.setattr(location_batch, "submit", submit)
    # The smaller upload limit fits one posting. The larger one can send both in a request.
    monkeypatch.setattr(index_facts_batch, "GATEWAY_MAX_BYTES", file_limit)
    monkeypatch.setattr(index_facts_batch, "MAX_BATCHES", 1)  # The fake provider stores one upload at a time.
    boards.rows[BOARD] = [listing(1), listing(2)]
    crawl_with_facts()
    assert [options.get("base_url") for options in opened] == [None, ai_route.GATEWAY_URL]
    assert "expires_after" not in location_batch.upload_options and location_batch.upload_options["extra_headers"]
    assert not any(name.startswith("prompt_cache_") for line in location_batch.requests for name in line["body"])
    assert "prompt_cache_breakpoint" not in json.dumps(location_batch.requests)
    assert "output_expires_after" not in attempts[1] and attempts[1]["extra_headers"]
    assert len(location_batch.requests) == 1
    assert index_rows("SELECT provider FROM rolewatch_index.description_batches") == [{"provider": "gateway"}]
    location_batch.terminal = True
    index_facts.run_index_facts()
    # Different titles keep separate read keys even when the description matches.
    assert len(index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")) == first_reads
    index_facts.run_index_facts()
    assert index_rows("SELECT provider FROM rolewatch_index.description_batches") == []
    assert len(index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")) == 2


def reading_digest():
    return reading_digests([description_facts.LOCATION_STEP])[description_facts.LOCATION_STEP]


def test_index_reads_run_in_several_batches_at_once(boards, location_batch, monkeypatch):
    monkeypatch.setattr(index_facts_batch, "MAX_REQUESTS", 1)
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl_with_facts()
    batches = index_rows("SELECT items FROM rolewatch_index.description_batches ORDER BY id")
    keys = [key for batch in batches for key in batch["items"]]
    assert [len(batch["items"]) for batch in batches] == [2, 1]
    assert len(set(keys)) == 3
    # The reads the batches hold are not submitted again while they run.
    location_batch.upload = lambda **_: pytest.fail("Submitted a read a batch already holds")
    assert not index_facts.poll_index_facts(select=True)
    assert len(index_rows("SELECT id FROM rolewatch_index.description_batches")) == 2


@pytest.mark.parametrize("reply_error", [None, "duplicate", "missing", "invalid"],
                         ids=["out_of_order", "duplicate", "missing", "invalid"])
def test_paired_location_batch_matches_each_reply_to_its_posting(
        boards, location_batch, monkeypatch, caplog, reply_error):
    descriptions = ["Remote systems in Brazil.", "Remote pipelines in Canada.", "Remote tooling in Chile."]
    boards.rows[BOARD] = [listing(number, content=description) for number, description in enumerate(descriptions, 1)]
    location_batch.paired_reply_error = reply_error
    crawl_with_facts()
    request, solo = location_batch.requests
    assert request["body"]["max_output_tokens"] == 2 * description_facts.LOCATION_OUTPUT_LIMIT
    pair = json.loads(request["body"]["input"][1]["content"])
    singleton = json.loads(solo["body"]["input"][1]["content"])
    batch, = index_rows("SELECT items,reading_digest FROM rolewatch_index.description_batches")
    assert batch["reading_digest"] == index_facts_batch.paired_reading_digest()
    assert len(batch["items"]) == 3
    assert [ref[3] for ref in batch["items"].values() if len(ref) == 4] == [request["custom_id"]]

    location_batch.terminal = True
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    index_facts.run_index_facts()
    step = digests([description_facts.LOCATION_STEP])[description_facts.LOCATION_STEP]
    rows = index_rows("SELECT read_digest,facts,reading_digest FROM rolewatch_index.saved_facts WHERE step_digest=%s", step)
    assert not index_rows("SELECT id FROM rolewatch_index.description_batches")
    usage, = index_rows("SELECT spent_dollars FROM rolewatch_control.daily_budgets WHERE budget='index_facts'")
    assert usage["spent_dollars"] == 2 * Decimal("0.000054475")
    settled, = (event for event in caplog.records if event.message == "index_location_batch_finished")
    assert (settled.reads, settled.requests) == (3, 2)

    expected = {singleton["description"]: reading_digest()}
    if reply_error != "duplicate":
        accepted = pair if reply_error is None else pair[1:]
        expected.update({entry["description"]: index_facts_batch.paired_reading_digest() for entry in accepted})
    assert {row["facts"]["work_options"]["claims"][0]["quote"]: row["reading_digest"] for row in rows} == expected
    assert all(store.saved_posting_facts(step, row["read_digest"]) for row in rows)


def test_index_reads_missing_board_facts_before_board_tags_that_prose_can_expand(disposable_database, location_batch):
    cases = json.loads((Path(__file__).parents[1] / "fixtures/posting_facts_eval.json").read_text())["cases"]
    payloads = {row["id"]: row["posting"]["board"]["payload"] for row in cases if row["posting"].get("board")}
    greenhouse = payloads["incident-greenhouse-worksites-attendance-form"]
    lever = payloads["incident-lever-remote-form-without-location-questions"]
    ashby = payloads["kept-ashby-remote-country-brazil"]
    ashby_url = "https://api.ashbyhq.com/posting-api/job-board/acme"
    description = "This position is remote anywhere in the United States or Brazil."
    settings = Settings(residence="BR", work_arrangements=["remote"])
    boards = {}
    examples = [
        ("greenhouse", BOARD, {**greenhouse, "location": {"name": ""}}, False),
        ("lever", "https://api.lever.co/v0/postings/acme", lever, False),
        ("greenhouse", BOARD, {**greenhouse, "location": {"name": "Onsite - Austin, TX"}}, True),
        ("ashby", ashby_url,
         {**ashby, "location": "United States", "address": {"postalAddress": {"addressCountry": "United States"}}}, True),
        ("ashby", ashby_url, ashby, False),
    ]
    with store.db(control=True) as conn:
        for number, (kind, url, raw, would_exclude) in enumerate(examples, 1):
            index_store.register_source(conn, kind, url, "Acme", "workspace")
            posting = index_posting(number, title=f"Engineer {number}", raw=raw, description=f"{description} ({number})")
            list_posting(conn, url, posting)
            facts = boards[posting["title"]] = board_facts(kind, raw, posting)
            if would_exclude:
                assert check(facts, settings).outcome == "excluded"

    location_batch.silent = {"Engineer 5"}
    index_facts.run_index_facts(announce=lambda _: None)
    requests = [json.loads(item["body"]["input"][1]["content"]) for item in location_batch.requests]
    postings = [posting for request in requests for posting in (request if isinstance(request, list) else [request])]
    assert [posting["title"] for posting in postings] == ["Engineer 2", "Engineer 1", "Engineer 5",
                                                          "Engineer 4", "Engineer 3"]
    location_batch.terminal = True
    summary = index_facts.run_index_facts()
    assert summary["unread_share"] == 0
    assert summary["silent_share"] == 1 / 5
    assert summary["by_source_kind"]["ashby"]["silent_share"] == 1 / 2
    titles = {row["id"]: row["title"] for row in index_rows("SELECT id,title FROM rolewatch_index.openings")}
    step = digests((description_facts.LOCATION_STEP,))[description_facts.LOCATION_STEP]
    with store.db(control=True) as conn:
        assert not list(index_store.unread_versions(conn, step))
        for row, _, saved in index_store.match_facts(conn, titles, index_match.fact_steps()):
            assert check(merge(boards[titles[row["id"]]], saved[step]), settings).outcome == "continue"


def test_collecting_a_big_batch_keeps_the_facts_lease_alive(disposable_database, monkeypatch):
    claim = uuid4()
    with store.db(control=True) as conn:
        assert index_store.claim_description_facts(conn, claim)
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()+interval '1 second'")
    monkeypatch.setattr(index_facts_batch, "RENEW_SECONDS", 0)
    assert list(index_facts_batch.holding_lease(["a", "b"], claim)) == ["a", "b"]
    row, = index_rows("SELECT expires_at > clock_timestamp() + interval '4 minutes' AS renewed FROM rolewatch_index.description_facts_lease")
    assert row["renewed"]
    # A lapsed lease that nobody took over is still ours, so a slow save does not cancel its own poll.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()-interval '1 second'")
    assert list(index_facts_batch.holding_lease(["a"], claim)) == ["a"]
    # Once another poll claims it, the stale poll stops and its save rolls back.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()-interval '1 second'")
        assert index_store.claim_description_facts(conn, uuid4())
    with pytest.raises(CancelledError):
        list(index_facts_batch.holding_lease(["a"], claim))


def test_settling_a_batch_commits_only_under_the_lease_it_still_holds(boards, location_batch, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    crawl_with_facts()
    job = index_rows("SELECT * FROM rolewatch_index.description_batches")[0]
    with pytest.raises(RuntimeError, match="Unknown location batch format"):
        index_facts_batch.collect(location_batch, job | {"reading_digest": "unsupported"}, uuid4())
    facts = {key: (PostingFacts(), {}) for key in job["items"]}
    mine, taken = uuid4(), uuid4()

    def lapse(conn):
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()-interval '1 second'")

    # Another poll took over a lapsed lease: the stale settle saves nothing and keeps the batch for its owner.
    with store.db(control=True) as conn:
        assert index_store.claim_description_facts(conn, mine)
        lapse(conn)
        assert index_store.claim_description_facts(conn, taken)
    with pytest.raises(CancelledError):
        index_facts_batch.finish(job, mine, facts, Decimal(0), 0, 0)
    assert index_rows("SELECT id FROM rolewatch_index.description_batches")
    assert not index_rows("SELECT 1 FROM rolewatch_index.saved_facts")

    # If PostgreSQL rejects a write on page two, the batch remains retryable.
    with store.db(control=True) as conn:
        index_store.release_description_facts(conn, taken)
        assert index_store.claim_description_facts(conn, mine)
    retry_inputs = index_rows("SELECT * FROM rolewatch_index.read_input_tokens")
    assert retry_inputs
    invalid = {str(i): (PostingFacts(), {}) for i in range(500)}
    invalid["bad"] = (PostingFacts(), {"quote": "\x00"})
    with pytest.raises(UntranslatableCharacter):
        index_facts_batch.finish(job, mine, invalid, Decimal(0), 0, 0)
    assert not index_rows("SELECT 1 FROM rolewatch_index.saved_facts")
    assert index_rows("SELECT * FROM rolewatch_index.description_batches") == [job]
    assert index_rows("SELECT * FROM rolewatch_index.read_input_tokens") == retry_inputs
    for ledger in ("daily_budgets", "provider_usage"):
        holds = index_rows(f"SELECT sum(reserved_dollars) AS held FROM rolewatch_control.{ledger}")
        assert holds == [{"held": job["hold_dollars"]}]

    # Retrying with the same lease commits even if the lease clock expires during the write.
    save = store.save_posting_facts

    def save_slowly(*args, conn, **kwargs):
        save(*args, conn=conn, **kwargs)
        lapse(conn)

    monkeypatch.setattr(store, "save_posting_facts", save_slowly)
    index_facts_batch.finish(job, mine, facts, Decimal(0), 0, 0)
    assert not index_rows("SELECT id FROM rolewatch_index.description_batches")
    assert index_rows("SELECT 1 FROM rolewatch_index.saved_facts")
    row, = index_rows("SELECT expires_at > clock_timestamp() + interval '4 minutes' AS live FROM rolewatch_index.description_facts_lease")
    assert row["live"]


def test_index_reads_start_on_their_own_poll_and_retry_a_lost_lease(boards, location_batch, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    crawl()
    # Only a selecting poll scans. The worker selects hourly, so reads never wait for a crawl to finish.
    assert not index_facts.poll_index_facts(select=False)
    # With no ceiling to read under, a new crawl still gets its coverage report, once.
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    assert not index_facts.poll_index_facts(select=True)
    row, = index_rows("SELECT summary FROM rolewatch_index.crawl_runs")
    assert row["summary"]["description_facts"]["unread"] == 1
    select = index_facts.unread_backlogs
    # A selection looks only at the newest `limit` unread versions, so a restart rescans a window, not the index.
    step = digests((description_facts.LOCATION_STEP,))[description_facts.LOCATION_STEP]
    with store.db(control=True) as conn:
        assert sum(map(len, select(conn, step, 0))) == 0
        assert sum(map(len, select(conn, step, 1))) == 1
    monkeypatch.setattr(index_facts, "unread_backlogs", lambda *_: pytest.fail("Selected without room for a read"))
    # A background share below the maximum output cost cannot buy a read.
    monkeypatch.setenv("INFERENCE_DAILY_USD", ceiling_for_background(index_facts_batch.minimum_cost() - Decimal("0.000001")))
    assert not index_facts.poll_index_facts(select=True)
    monkeypatch.setenv("INFERENCE_DAILY_USD", "4")
    # A read another process saves after the unlocked selection is not submitted again.
    def select_then_read_elsewhere(conn, step_digest, limit):
        backlogs = select(conn, step_digest, limit)
        for key in chain.from_iterable(backlogs):
            store.save_posting_facts(step_digest, key, PostingFacts())
        return backlogs

    monkeypatch.setattr(index_facts, "unread_backlogs", select_then_read_elsewhere)
    assert not index_facts.poll_index_facts(select=True)
    assert not location_batch.requests
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.saved_facts")
    monkeypatch.setattr(index_facts, "unread_backlogs", select)

    # A poll that finds another process holding the lease asks the next poll to select, rather than losing the selection.
    with store.db(control=True) as conn:
        assert index_store.claim_description_facts(conn, uuid4())
    assert index_facts.poll_index_facts(select=True)
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.description_facts_lease")

    # The selection holds no lease, however long it runs. Losing the lease while submitting asks the next poll to select.
    renew = index_store.renew_description_facts

    def lose_lease(conn, claim_id):
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()")
        index_store.claim_description_facts(conn, uuid4())
        renew(conn, claim_id)

    monkeypatch.setattr(index_store, "renew_description_facts", lose_lease)
    assert index_facts.poll_index_facts(select=True)
    assert not location_batch.requests and not index_rows("SELECT 1 FROM rolewatch_index.description_batches")
    monkeypatch.setattr(index_store, "renew_description_facts", renew)
    assert not index_facts.poll_index_facts(select=True)
    assert len(location_batch.requests) == 1
    assert index_rows("SELECT batch_id FROM rolewatch_index.description_batches") == [{"batch_id": "batch-1"}]
    # A crawl that ends while the batch runs still gets its coverage report, and nothing else is submitted.
    location_batch.upload = lambda **_: pytest.fail("Submitted while a batch runs")
    crawl(12)
    assert not index_facts.poll_index_facts(select=True)
    row, = index_rows("SELECT summary FROM rolewatch_index.crawl_runs ORDER BY id DESC LIMIT 1")
    assert row["summary"]["description_facts"]["unread"] == 1


def test_index_facts_poll_reads_one_window_at_a_time(boards, location_batch, monkeypatch):
    monkeypatch.setattr(index_facts, "SCAN_WINDOW", 1)
    boards.rows[BOARD] = [listing(number, title=f"Role {number}", content=f"Remote role {number}")
                          for number in range(1, 4)]
    crawl_with_facts()
    first, = (item["custom_id"] for item in location_batch.requests)
    # The batch in flight still counts as unread, so the next window reaches past it once the batch settles.
    location_batch.terminal = True
    assert not index_facts.poll_index_facts(select=True)
    second, = (item["custom_id"] for item in location_batch.requests)
    assert second != first
    assert index_rows("SELECT count(*) AS saved FROM rolewatch_index.saved_facts") == [{"saved": 1}]


@pytest.mark.parametrize("blocked", ["zero", "spent", "full", "unconfigured"])
def test_worker_publishes_free_demand_without_a_paid_slot(boards, location_batch, monkeypatch, blocked):
    step = digests([description_facts.LOCATION_STEP])[description_facts.LOCATION_STEP]
    paid = listing(1, content="Remote position building data pipelines.")
    if blocked == "full":
        monkeypatch.setattr(index_facts_batch, "MAX_BATCHES", 1)
        boards.rows[BOARD] = [paid]
        crawl_with_facts()
    monkeypatch.setattr(description_facts, "location_silent", LOCATION_SILENT)
    silent = listing(3, location={"name": "Remote - Brazil"}, content="Build and maintain our search platform.")
    carried = listing(4, content="This position is remote within the United States only.")
    special = listing(2, content="Candidates must be authorized to work in the United States.")
    boards.rows[BOARD] = [paid, special, silent, carried, listing(5)]
    crawl(12)
    rows = index_rows("""SELECT o.id,v.version,b.location_digest FROM rolewatch_index.openings o
                         JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                         JOIN rolewatch_index.version_board_facts b USING (opening_id,version)
                         ORDER BY o.id""")
    paid, special, silent, carried, _ = rows
    with store.db(control=True) as conn:
        index_store.demand_reads(conn, [(row["id"], row["version"]) for row in rows[:-1]])
        store.save_posting_facts("0" * 64, carried["location_digest"], PostingFacts(),
                                 (reading_digest(), {"work_options": []}), conn=conn)
    if blocked == "zero":
        monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    if blocked == "spent":
        with store.bind_workspace(INDEX_WORKSPACE_ID), paid_usage.daily_budget(index_facts_batch.BUDGET):
            prior = paid_usage.reserve_call("openai", 4 * BACKGROUND_SHARE)
            paid_usage.record_usage(prior, estimated_dollars=4 * BACKGROUND_SHARE)
    if blocked == "unconfigured":
        monkeypatch.delenv("OPENAI_API_KEY")
        monkeypatch.setattr(index_facts, "OpenAI", lambda **_: pytest.fail("Constructed a provider without a key"))
    monkeypatch.setattr(location_batch, "count_input", lambda **_: pytest.fail("Counted unfunded tokens"))
    monkeypatch.setattr(description_facts, "extract", lambda *_: pytest.fail("Started an unfunded detail read"))
    monkeypatch.setattr(index_facts, "DEMAND_PER_POLL", 2)
    monkeypatch.setattr(index_facts, "unread_backlogs", lambda *_: pytest.fail("Scanned the undemanded index"))
    with store.connection_pool(max_size=1) as pool, store.bind_connection_pool(pool):
        assert not index_facts.poll_index_facts(select=True)
        assert not index_rows("SELECT 1 FROM rolewatch_index.saved_facts WHERE step_digest=%s", step)
        # Simulate a new search re-demanding a paid posting. This does not put it ahead of unchecked work.
        with store.db(control=True) as conn:
            index_store.demand_reads(conn, [(paid["id"], paid["version"])])
        assert not index_facts.poll_index_facts(select=False)
    assert {row["read_digest"] for row in index_rows(
        "SELECT read_digest FROM rolewatch_index.saved_facts WHERE step_digest=%s", step
    )} == {silent["location_digest"], carried["location_digest"]}
    assert {row["opening_id"] for row in index_rows("SELECT opening_id FROM rolewatch_index.location_keys")} == {
        silent["id"], carried["id"],
    }
    assert {row["opening_id"] for row in index_rows("SELECT opening_id FROM rolewatch_index.read_demand")} == {
        paid["id"], special["id"],
    }
    assert len(index_rows("SELECT id FROM rolewatch_index.description_batches")) == (blocked == "full")


def test_zero_budget_backlog_cli_leaves_reads_demand_and_reports_untouched(boards, monkeypatch, capsys):
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    boards.rows[BOARD] = [listing(1, location={"name": "Remote - Brazil"})]
    crawl()
    monkeypatch.setattr(index_facts, "OpenAI", lambda **_: pytest.fail("Constructed a client in a dry run"))
    with store.db(control=True) as conn:
        index_store.demand_reads(conn, [(row["id"], row["current_version"]) for row in conn.execute(
            "SELECT id,current_version FROM rolewatch_index.openings")])
    before = index_rows("SELECT summary FROM rolewatch_index.crawl_runs")
    index_crawl.main(["facts-backlog"])
    assert "1 clear locations would settle" in capsys.readouterr().out
    for table in ("saved_facts", "location_keys", "location_keys_scan"):
        assert not index_rows(f"SELECT 1 FROM rolewatch_index.{table}")
    assert index_rows("SELECT free_checked_at FROM rolewatch_index.read_demand") == [{"free_checked_at": None}]
    assert index_rows("SELECT summary FROM rolewatch_index.crawl_runs") == before


@pytest.mark.parametrize("superseded", [1, 2])
def test_selection_retries_superseded_key_publication(boards, location_batch, monkeypatch, superseded):
    publish = index_store.save_location_keys
    scans = []

    def publish_after_another_scan(conn, keys, revision):
        if len(scans) < superseded:
            with store.db(control=True) as registry:
                index_store.start_location_keys_scan(registry)
        scans.append(publish(conn, keys, revision))
        return scans[-1]

    monkeypatch.setattr(index_store, "save_location_keys", publish_after_another_scan)
    assert not index_facts.poll_index_facts(select=True)
    assert scans == [False] * superseded + [True]


def test_free_poll_retries_unsaved_keys_without_replacing_the_saved_read(boards, monkeypatch):
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    crawl()
    monkeypatch.setattr(index_facts, "KEYS_PER_SCAN", 1)
    location, detail = index_match.fact_steps()
    target = index_posting(1, raw={"location": {"name": "Remote - Brazil"}})
    newer = index_posting(2, description="Another posting.")
    with store.db(control=True) as conn:
        opening = list_posting(conn, BOARD, target)
        other = list_posting(conn, BOARD, newer)
        store.save_posting_facts(location, index_store.location_digest(newer, index_version.read_board_facts("greenhouse", newer)), PostingFacts(), conn=conn)
        version = conn.execute("SELECT current_version FROM rolewatch_index.openings WHERE id=%s",
                               (opening,)).fetchone()["current_version"]
        index_store.demand_reads(conn, [(opening, version)])

    save_keys = index_store.save_location_keys

    def fail_targeted_publish(conn, keys, revision):
        if keys.rows[0][0] == opening:
            raise RuntimeError("fixture publication failure")
        return save_keys(conn, keys, revision)

    with monkeypatch.context() as fail_publication:
        fail_publication.setattr(index_store, "save_location_keys", fail_targeted_publish)
        assert not index_facts.poll_index_facts(select=True)
    before = index_rows("SELECT saved_xid FROM rolewatch_index.saved_facts WHERE step_digest=%s ORDER BY read_digest",
                        location)
    assert len(before) == 2
    assert index_rows("SELECT free_checked_at FROM rolewatch_index.read_demand") == [{"free_checked_at": None}]
    assert index_rows("SELECT opening_id FROM rolewatch_index.location_keys") == [{"opening_id": other}]
    refresh = index_facts.refresh_location_keys

    def save_new_detail_after_publish(ids):
        published = refresh(ids)
        with store.db(control=True) as conn:
            store.save_posting_facts(detail, description_facts.read_key(target), PostingFacts(), conn=conn)
        return published

    with monkeypatch.context() as concurrent_read:
        concurrent_read.setattr(index_facts, "refresh_location_keys", save_new_detail_after_publish)
        assert not index_facts.poll_index_facts(select=False)
    assert index_rows("SELECT free_checked_at FROM rolewatch_index.read_demand") == [{"free_checked_at": None}]
    assert not index_facts.poll_index_facts(select=False)
    assert index_rows("SELECT saved_xid FROM rolewatch_index.saved_facts WHERE step_digest=%s ORDER BY read_digest",
                      location) == before
    assert index_rows("SELECT opening_id FROM rolewatch_index.location_keys ORDER BY opening_id") == [
        {"opening_id": opening}, {"opening_id": other},
    ]
    assert not index_rows("SELECT 1 FROM rolewatch_index.read_demand")


def test_remote_detail_demand_waits_for_funding(boards, location_batch, monkeypatch):
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    text = "Applicants must reside in the United States."
    remote = index_posting(2, description=text, raw={"location": {"name": "Remote"}})
    location, detail = index_match.fact_steps()
    with store.db(control=True) as conn:
        opening = list_posting(conn, BOARD, remote)
        # The reader confirmed the mode but the authorization question is still open.
        store.save_posting_facts(location, index_store.location_digest(remote, index_version.read_board_facts("greenhouse", remote)),
                                 index_version.validate_facts(index_version.read_board_facts("greenhouse", remote)), conn=conn)
    settings = Settings(residence="BR", work_arrangements=["remote"])
    assert opening in {row["id"] for row in index_match.match(None, {}, settings)}

    calls = []
    claim = Claim(value=ApplicationRequirement(kind="residency", country="US"), source="description",
                  ref="description", quote=text)

    def read(posting, step):
        assert step == description_facts.STEP
        calls.append(posting["description"])
        return PostingFacts(application_requirements=Fact(claims=[claim])), {}

    monkeypatch.setattr(description_facts, "extract", read)
    with monkeypatch.context() as unfunded:
        unfunded.setenv("INFERENCE_DAILY_USD", "0")
        assert not index_facts.poll_index_facts(select=False)
    assert not calls
    assert index_rows("SELECT opening_id,detail_due FROM rolewatch_index.read_demand") == [
        {"opening_id": opening, "detail_due": True},
    ]
    assert not index_facts.poll_index_facts(select=True)
    assert calls == [text]
    assert {row["step_digest"] for row in index_rows("SELECT step_digest FROM rolewatch_index.saved_facts")} == {
        location, detail,
    }
    assert opening not in {row["id"] for row in index_match.match(None, {}, settings)}


def test_saved_remote_details_do_not_settle_an_unread_location(boards, monkeypatch):
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    monkeypatch.setattr(description_facts, "extract", lambda *_: pytest.fail("Detail facts already exist"))
    posting = index_posting(1, description="Applicants must reside in the United States.",
                            raw={"location": {"name": "Remote"}})
    location, detail = index_match.fact_steps()
    key = description_facts.read_key(posting)
    with store.db(control=True) as conn:
        opening = list_posting(conn, BOARD, posting)
        store.save_posting_facts(detail, key, PostingFacts(), conn=conn)
    assert opening in {row["id"] for row in index_match.match(None, {}, Settings(work_arrangements=["remote"]))}
    assert not index_facts.poll_index_facts(select=False)
    assert not index_rows("SELECT 1 FROM rolewatch_index.saved_facts WHERE step_digest=%s", location)
    assert index_rows("SELECT opening_id FROM rolewatch_index.read_demand") == [{"opening_id": opening}]


def test_funded_detail_queue_rotates_failed_and_duplicate_reads(boards, location_batch, monkeypatch):
    monkeypatch.setattr(index_facts, "DETAIL_READS_PER_SELECTION", 2)
    location, detail = index_match.fact_steps()
    refs, keys = [], []
    with store.db(control=True) as conn:
        for number, text in enumerate(("First requirement.", "First requirement.", "Later requirement."), 1):
            posting = index_posting(number, title="Remote Engineer", description=text)
            opening = list_posting(conn, BOARD, posting)
            version = conn.execute("SELECT current_version FROM rolewatch_index.openings WHERE id=%s",
                                   (opening,)).fetchone()["current_version"]
            refs.append((opening, version))
            keys.append(description_facts.read_key(posting))
        for _, version in refs:
            store.save_posting_facts(location, version, PostingFacts(), conn=conn)
        index_store.demand_reads(conn, [], detail=refs)

    attempts = []

    def read(posting, step):
        assert step == description_facts.STEP
        attempts.append(posting["description"])
        if posting["description"] == "First requirement.":
            raise RuntimeError("fixture detail read failure")
        return PostingFacts(), {}

    monkeypatch.setattr(description_facts, "extract", read)
    assert not index_facts.poll_index_facts(select=True)
    assert attempts == ["First requirement."]
    assert not index_facts.poll_index_facts(select=True)
    assert "Later requirement." in attempts[1:]
    assert index_rows("SELECT read_digest FROM rolewatch_index.saved_facts WHERE step_digest=%s", detail) == [
        {"read_digest": keys[-1]},
    ]
    assert len(index_rows("SELECT 1 FROM rolewatch_index.read_demand WHERE detail_due")) == 3


def test_index_reads_each_description_once_and_carries_old_detail_replies(boards, location_batch, monkeypatch):
    monkeypatch.setattr(description_facts, "location_silent", LOCATION_SILENT)
    shared = "Remote role building data pipelines."
    quote = "Candidates must be authorized to work in the United States."
    restricted = "Build data pipelines. " + quote
    boards.rows[BOARD] = [listing(1, location={"name": "Remote - Brazil"}), listing(2, title="Data Engineer", content=shared),
                          listing(3, title="Pipeline Engineer", content=shared),
                          listing(4, title="Platform Engineer", content=restricted),
                          listing(5, title="Infra Engineer", content=quote)]
    step = description_facts.STEP
    detail, details = digests([step])[step], []

    def extract(posting, step):
        assert step == description_facts.STEP
        details.append(posting["title"])
        return PostingFacts(), {}

    # Older replies kept long evidence as spans and included a primary-work group.
    old_reading = {"application_requirements": [{"kind": "work_authorization", "country": "United States",
                                                "cadence": None,
                                                "quote": {"$at": [restricted.index(quote), len(restricted)]}}],
                   "employment": {"employment_types": [], "local_payroll_only": None},
                   "pay": [], "employer_hq_country": None, "role_level": None,
                   "primary_work": [{"quote": "Build data pipelines."}]}
    monkeypatch.setattr(description_facts, "extract", extract)
    crawl()
    with store.db(control=True) as conn:  # A reader change leaves a silent posting's board facts to read from its payload.
        conn.execute("""UPDATE rolewatch_index.version_board_facts b SET revision='stale',location_digest=NULL
                        FROM rolewatch_index.posting_versions v
                        WHERE (v.opening_id,v.version)=(b.opening_id,b.version) AND v.posting->>'title'='Engineer 1'""")
        key = description_facts.read_key({"title": "Platform Engineer", "description": restricted})
        previous = read_reuse.KEPT[step][-1].step_digest
        store.save_posting_facts(previous, key, PostingFacts(), ("old", old_reading), conn=conn)
    index_store.activate_board_facts_reader()
    assert index_store.refresh_board_facts() == 1
    assert not index_facts.poll_index_facts(select=True)
    requests = [json.loads(item["body"]["input"][1]["content"]) for item in location_batch.requests]
    postings = [posting for request in requests for posting in (request if isinstance(request, list) else [request])]
    assert sorted(posting["description"] for posting in postings) == sorted([shared, shared, restricted, quote])
    assert not details
    carried = store.saved_posting_facts(detail, key)
    evidence, = carried.application_requirements.claims
    assert (evidence.value.country, evidence.quote) == ("US", quote)
    assert index_rows("SELECT reading FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                      detail, key) == [{"reading": {k: v for k, v in old_reading.items() if k != "primary_work"}}]
    location_batch.terminal = True
    assert index_facts.run_index_facts()["unread_share"] == 0
    facts = [row["facts"] for row in index_rows(
        "SELECT facts FROM rolewatch_index.saved_facts WHERE step_digest=%s", digests([description_facts.LOCATION_STEP])[description_facts.LOCATION_STEP])]
    assert sorted(len(PostingFacts.model_validate(value).work_options.claims) for value in facts) == [0, 0, 0, 1, 1]


@pytest.mark.parametrize("ceiling", ["background", "location"])
def test_index_reads_stop_at_the_smaller_daily_limit(boards, location_batch, monkeypatch, caplog, ceiling):
    # Leave room for one hold. A search-selected posting wins even when a newer one is waiting.
    if ceiling == "background":
        monkeypatch.setenv("INFERENCE_DAILY_USD", "0.005")
    else:
        monkeypatch.setenv("INFERENCE_DAILY_USD", "20")
        with store.bind_workspace(INDEX_WORKSPACE_ID), paid_usage.daily_budget(index_facts_batch.BUDGET):
            spent = index_facts_batch.DAILY_USD - Decimal("0.003")
            paid_usage.record_usage(paid_usage.reserve_call("openai", spent), estimated_dollars=spent)
    boards.rows[BOARD] = [listing(n, title=f"Role {n}", content="Remote work.") for n in (1, 2)]
    crawl()
    with store.db(control=True) as conn:
        row = conn.execute("SELECT id,current_version FROM rolewatch_index.openings WHERE title='Role 1'").fetchone()
        index_store.demand_reads(conn, [(row["id"], row["current_version"])])
    assert not index_facts.poll_index_facts(select=True)
    request, = location_batch.requests
    assert json.loads(request["body"]["input"][1]["content"])["title"] == "Role 1"
    assert any(r.message == "index_facts_idle" and r.reason == "budget_spent" for r in caplog.records)
    with store.bind_workspace(INDEX_WORKSPACE_ID), paid_usage.daily_budget(
            index_facts_batch.BUDGET, index_facts_batch.DAILY_USD), pytest.raises(paid_usage.PaidUsageLimit) as full:
        paid_usage.reserve_call("openai", index_facts_batch.minimum_cost())
    assert full.value.reason == (paid_usage.BACKGROUND_CEILING if ceiling == "background" else "budget_index_facts")


@pytest.mark.parametrize("settlement,spend", [
    ("responses", Decimal("0.000054475")),
    ("description_only", Decimal("0.000054475")),
    ("missing_write_usage", Decimal("0.0000551")),
])
def test_crawl_reserves_batch_cost_after_the_crawl_and_settles_it_after_a_restart(
        boards, location_batch, settlement, spend, caplog, monkeypatch):
    description_only = settlement == "description_only"
    first = "Work remotely from the United States and Brazil." if description_only else "Workplace missing."
    boards.rows[BOARD] = [listing(1, content=first), listing(2, content="Board-tagged.", location={"name": "Remote - Canada"})]
    monkeypatch.setenv("INFERENCE_DAILY_USD", ceiling_for_background("0.00208"))  # Room for one read.

    def on_submit():
        assert index_rows("SELECT state FROM rolewatch_index.crawl_runs") == [{"state": "complete"}]
        with store.bind_workspace(INDEX_WORKSPACE_ID), paid_usage.daily_budget("index_facts"):
            # A different transaction sees the outstanding hold before the provider returns.
            with pytest.raises(paid_usage.PaidUsageLimit) as full:
                paid_usage.reserve_call("openai", Decimal("0.00005"))
            assert full.value.reason == paid_usage.BACKGROUND_CEILING

    location_batch.on_submit = on_submit
    if settlement == "missing_write_usage":
        location_batch.response_details = {"cached_tokens": 20}
    crawl_with_facts()
    assert len(location_batch.requests) == 1
    batch, = index_rows("SELECT hold_dollars,endpoint FROM rolewatch_index.description_batches")
    # 100 counted input tokens at the cache-write rate and the maximum output, at the batch rate.
    assert batch == {"hold_dollars": Decimal("0.00205425"), "endpoint": "/v1/responses"}
    ledger, = index_rows("SELECT spent_dollars,reserved_dollars FROM rolewatch_control.daily_budgets WHERE budget='index_facts'")
    assert ledger == {"spent_dollars": 0, "reserved_dollars": batch["hold_dollars"]}
    row, = index_rows("SELECT summary FROM rolewatch_index.crawl_runs")
    assert row["summary"]["description_facts"]["unread_share"] == 1
    # Simulate a worker losing the successful create response before it records the provider ID.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.description_batches SET batch_id=NULL")
        if description_only:
            old_key = conn.execute("""SELECT read_digest FROM rolewatch_index.posting_versions
                                      WHERE description_digest=%s""", (index_text.digest(first),)).fetchone()["read_digest"]
            conn.execute("""UPDATE rolewatch_index.description_batches SET step_digest=%s,
                             reading_digest=%s,items=jsonb_build_object(%s::text,items->%s)""",
                         ("0" * 64, index_facts_batch.DESCRIPTION_ONLY, old_key, location_batch.requests[0]["custom_id"]))
            request, = location_batch.requests
            request["custom_id"] = old_key
            request["body"]["input"][1]["content"] = json.dumps({"title": "Engineer 1", "description": first})

    def fail_demand(*_):
        raise RuntimeError("fixture demand failure")

    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    with monkeypatch.context() as unavailable_demand:
        unavailable_demand.setattr(index_store, "free_read_demand", fail_demand)
        assert not index_facts.poll_index_facts(select=False)
    assert index_rows("SELECT batch_id FROM rolewatch_index.description_batches") == [{"batch_id": "batch-1"}]
    # Allow collection while paid submission is disabled, such as after a worker restart.
    location_batch.terminal = True
    index_facts.run_index_facts()
    ledger, = index_rows("SELECT spent_dollars,reserved_dollars FROM rolewatch_control.daily_budgets WHERE budget='index_facts'")
    assert ledger == {"spent_dollars": spend, "reserved_dollars": 0}
    settled, = (event for event in caplog.records if event.message == "index_location_batch_finished")
    assert (settled.reads, settled.paid_reads, settled.cache_hit_reads, settled.assumed_reads) == (1, 1, 1, 0)
    assert settled.cost_usd == float(spend)
    row, = index_rows("SELECT summary FROM rolewatch_index.crawl_runs")
    if description_only:
        saved, = index_rows("SELECT step_digest,read_digest,facts,reading FROM rolewatch_index.saved_facts")
        assert saved["reading"]["work_options"][0]["hiring_area"] == ["United States", "Brazil"]
        assert saved["read_digest"] == old_key
        assert saved["step_digest"] == "0" * 64
        assert saved["facts"]["work_options"]["claims"][0]["value"]["mode"] == "remote"
        assert row["summary"]["description_facts"]["unread_share"] == 1
    else:
        assert row["summary"]["description_facts"]["by_source_kind"]["greenhouse"]["unread"] == 1
        assert row["summary"]["description_facts"]["silent_share"] == 1
    assert not index_rows("SELECT batch_id FROM rolewatch_index.description_batches")


@pytest.mark.parametrize("status,spend,assumed", [("failed", 0, 0), ("expired", Decimal("0.00205425"), 1),
                                                   ("cancelled", Decimal("0.00205425"), 1)])
def test_a_batch_that_ends_without_replies_settles_its_hold(boards, location_batch, caplog, status, spend, assumed):
    """A batch that failed validation ran nothing. One that expired or was cancelled may have run, so it costs its hold."""
    boards.rows[BOARD] = [listing(1, content="Workplace missing.")]
    crawl_with_facts()
    location_batch.terminal, location_batch.status = True, status
    index_facts.run_index_facts()
    ledger, = index_rows("SELECT spent_dollars,reserved_dollars FROM rolewatch_control.daily_budgets WHERE budget='index_facts'")
    assert ledger == {"spent_dollars": spend, "reserved_dollars": 0}
    settled, = (event for event in caplog.records if event.message == "index_location_batch_finished")
    assert (settled.status, settled.seen, settled.assumed_reads) == (status, 0, assumed)
    assert not index_rows("SELECT batch_id FROM rolewatch_index.description_batches")


def test_a_submit_cut_short_by_a_deploy_reuses_its_saved_input_counts(boards, location_batch, monkeypatch):
    boards.rows[BOARD] = [listing(number, content=f"Build data pipelines {number}.") for number in (1, 2)]
    crawl()
    upload = location_batch.upload

    def stop_worker(**_):
        raise CancelledError

    monkeypatch.setattr(location_batch, "upload", stop_worker)
    assert index_facts.poll_index_facts(select=True)
    assert len(index_rows("SELECT input_tokens FROM rolewatch_index.read_input_tokens")) == 2
    monkeypatch.setattr(location_batch, "upload", upload)

    def count_shared_request_only(**body):
        assert json.loads(body["input"][1]["content"])["title"] == "", "Counted a saved read again"
        return SimpleNamespace(input_tokens=100)

    monkeypatch.setattr(location_batch, "count_input", count_shared_request_only)
    assert not index_facts.poll_index_facts(select=True)
    request, = location_batch.requests
    assert len(json.loads(request["body"]["input"][1]["content"])) == 2
    # Settling the batch drops its counts.
    location_batch.terminal = True
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    index_facts.run_index_facts()
    assert not index_rows("SELECT 1 FROM rolewatch_index.read_input_tokens")


@pytest.mark.parametrize("rejected_title", [None, "Engineer 2", ""], ids=["budget", "one_posting", "shared_request"])
def test_batch_counts_other_reads_when_one_is_too_large_or_invalid(
        boards, location_batch, monkeypatch, caplog, rejected_title):
    boards.rows[BOARD] = [
        listing(1, content="First job."), listing(2, content="Expensive job."), listing(3, content="Third job."),
    ]

    def count_input(**body):
        posting = json.loads(body["input"][1]["content"])
        if posting["title"] == rejected_title:
            response = httpx.Response(400, request=httpx.Request("POST", "https://api.openai.com"))
            raise APIStatusError("Input count failed", response=response, body=None)
        return SimpleNamespace(input_tokens=50_000 if posting["title"] == "Engineer 2" else 100)

    monkeypatch.setattr(location_batch, "count_input", count_input)
    monkeypatch.setenv("INFERENCE_DAILY_USD", ceiling_for_background("0.0042"))
    crawl_with_facts()
    if rejected_title == "":
        assert not location_batch.requests
        assert "index_facts_failed" in caplog.messages
        return
    titles = {json.loads(item["body"]["input"][1]["content"])["title"] for item in location_batch.requests}
    assert titles == {"Engineer 1", "Engineer 3"}
    if rejected_title:
        assert "index_location_count_rejected" in caplog.messages
    batch, = index_rows("SELECT hold_dollars FROM rolewatch_index.description_batches")
    assert batch["hold_dollars"] == Decimal("0.0041085")
