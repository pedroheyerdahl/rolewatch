"""Submit and settle the index's asynchronous location reads."""
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from itertools import batched, islice
from time import monotonic

from openai import APIStatusError, NotFoundError
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from . import ai_route, ai_steps, description_facts, index_store, paid_usage, store
from .config import INDEX_WORKSPACE_ID
from .telemetry import event

BUDGET = "index_facts"
# shortcut: remove the Chat parser after the upgrade and rollback window has ended.
CHAT_ENDPOINT = "/v1/chat/completions"
TERMINAL = {"completed", "failed", "expired", "cancelled"}
EXPIRY = {"anchor": "created_at", "seconds": 7 * 86400}
MAX_REQUESTS = 50_000
GATEWAY_MAX_REQUESTS = 1000  # The gateway's limit for one batch file.
MAX_BYTES = 180_000_000
# The gateway refuses an upload over 4 MiB (413), multipart envelope included. About 500 reads.
GATEWAY_MAX_BYTES = 4_000_000
# A batch is about 34M input tokens. OpenAI queues up to a billion a day for the reader's model, and the budget's holds
# bound how many fit at once, so this only caps the files in flight.
MAX_BATCHES = 12
# Each read's input is counted by the provider before it is held, one free call per read. At 12 at a time a 16k-read
# batch took about 20 minutes to prepare, which capped the backlog near 40k reads an hour.
COUNT_CONCURRENCY = 48
RENEW_SECONDS = 60
# A read ends in 70 to 110 output tokens on average (production, 10-11 Dec 2026, about 600k reads), far under the
# 1,280-token cap. A batch of thousands of reads averages out, so each read holds its counted input at the highest input
# rate plus about twice the mean output, and the batch settles at what it really cost. Holding every read at the cap
# held seven times the real cost and kept most of the day's background dollars idle.
EXPECTED_OUTPUT_TOKENS = 256


def pending(conn):
    """The batches in flight, oldest first."""
    return conn.execute("SELECT * FROM rolewatch_index.description_batches ORDER BY id").fetchall()


def count(client, provider, key, posting):
    """The provider's count of the read's input tokens, or None when it rejects the request. The gateway cannot count."""
    body = read_body(posting, provider)
    if provider == ai_route.GATEWAY:
        return paid_usage.response_input_bound(body)
    try:
        return paid_usage.count_response_input(client, body)
    except APIStatusError as error:
        if error.status_code not in {400, 413, 422}:
            raise
        event("index_location_count_rejected", level="warn", status_code=error.status_code, read_digest=key)
        return None


def gateway_body(body):
    """The gateway rejects OpenAI's explicit prompt-cache controls, so a gateway read goes without them."""
    messages = [message if isinstance(message["content"], str) else {
        **message, "content": [{name: part[name] for name in part if name != "prompt_cache_breakpoint"}
                               for part in message["content"]]} for message in body["input"]]
    return {**{name: body[name] for name in body if not name.startswith("prompt_cache_")}, "input": messages}


def read_body(posting, provider):
    body = description_facts.location_request(posting)
    return gateway_body(body) if provider == ai_route.GATEWAY else body


def request(key, posting, input_tokens, provider):
    """One batch line and its hold at the highest input rate and the expected output."""
    body = read_body(posting, provider)
    cost = paid_usage.response_cost(body, input_tokens, EXPECTED_OUTPUT_TOKENS) * paid_usage.OPENAI_BATCH_RATE
    line = (json.dumps({"custom_id": key, "method": "POST", "url": description_facts.LOCATION_ENDPOINT,
                        "body": body}, ensure_ascii=False) + "\n").encode()
    return line, cost


def minimum_cost():
    """The expected output alone is a lower bound on any hold."""
    model = description_facts.LOCATION_MODEL.split(":", 1)[1]
    return paid_usage.openai_batch_cost(model, 0, EXPECTED_OUTPUT_TOKENS)


def create_options(provider, expiry_name, key):
    """Options for creating a file or batch. OpenAI sets an expiry. The gateway keeps none and needs an idempotency key."""
    if provider == ai_route.GATEWAY:
        return {"extra_headers": {"Idempotency-Key": key}}
    return {expiry_name: EXPIRY}


def submit(client, provider, step_digest, backlogs, claim_id):
    """Upload public posting text and persist the hold before asking the provider to start one more batch. Returns how many
    reads the batch holds, which is none when the day's budget has no room for the first unread read that no batch in
    flight already holds.

    Each page's input counts are saved as they arrive, so a submit cut short by a deploy resumes where it stopped."""
    minimum = minimum_cost()
    with store.db(control=True) as conn:
        dollars = paid_usage.remaining_background(conn)
        if dollars < minimum:
            return 0
        in_flight = {key for job in pending(conn) for key in job["items"]}
        # A count belongs to one step's request.
        conn.execute("DELETE FROM rolewatch_index.read_input_tokens WHERE step_digest<>%s", (step_digest,))
    # Check the shared request once before isolating 4xx rejections from individual postings.
    if provider == ai_route.OPENAI:
        paid_usage.count_response_input(client, description_facts.location_request({"title": "", "description": ""}))
    items, content, maximum, requests = {}, bytearray(), Decimal(0), 0
    max_requests, max_bytes = ((GATEWAY_MAX_REQUESTS, GATEWAY_MAX_BYTES) if provider == ai_route.GATEWAY
                               else (MAX_REQUESTS, MAX_BYTES))
    # One request reads a description for every posting in the batch that has it, as reposts under other titles do.
    # Keyed by the description's digest, so the batch never holds a second copy of every text.
    readers = {}
    candidates = ((key, ref) for backlog in backlogs for key, ref in backlog.items() if key not in in_flight)
    with ThreadPoolExecutor(max_workers=COUNT_CONCURRENCY) as counters:
        while requests < max_requests and dollars - maximum >= minimum and (page := list(islice(candidates, 250))):
            store.check_worker_stopping()
            keys = [key for key, _ in page]
            with store.db(control=True) as conn:
                index_store.renew_description_facts(conn, claim_id)
                postings = index_store.postings_for_facts(conn, (ref for _, ref in page), active=True)
                # The selection ran without the lease, so another process may have read some of these since.
                read = index_store.saved_reads(conn, step_digest, keys)
                counted = index_store.counted_input_tokens(conn, step_digest, keys)
            ready = [(key, ref, postings[ref]) for key, ref in page if ref in postings and key not in read]
            # Only the first posting of a description not yet in the batch is counted. The others follow its read.
            texts = {key: sha256(posting["description"].encode()).digest() for key, _, posting in ready}
            firsts = {}
            for key, _, posting in ready:
                if texts[key] not in readers:
                    firsts.setdefault(texts[key], (key, posting))
            uncounted = [(key, posting) for key, posting in firsts.values() if key not in counted]
            if uncounted:
                counts = dict(zip((key for key, _ in uncounted),
                                  counters.map(lambda item: count(client, provider, *item), uncounted), strict=True))
                with store.db(control=True) as conn:
                    index_store.renew_description_facts(conn, claim_id)
                    # A byte bound is no provider count, so a later OpenAI submit must not reuse it.
                    if provider == ai_route.OPENAI:
                        index_store.save_input_tokens(conn, step_digest, counts)
                counted |= counts
            full = False
            for key, ref, posting in ready:
                if (reader := readers.get(texts[key])) is not None:
                    items[key] = [*ref, "0", reader]
                    continue
                if counted.get(key) is None:
                    continue
                line, cost = request(key, posting, counted[key], provider)
                if maximum + cost > dollars or len(content) + len(line) > max_bytes:
                    # A smaller read later in the page may still fit. The rest wait for the next selection.
                    full = True
                    continue
                content.extend(line)
                maximum += cost
                items[key] = [*ref, str(cost)]
                readers[texts[key]] = key
                requests += 1
                if requests == max_requests:
                    full = True
                    break
            if full:
                break
    if not items:
        return 0
    file_id = client.files.create(file=("location.jsonl", bytes(content)), purpose="batch",
                                  **create_options(provider, "expires_after", "rolewatch-file-" + sha256(content).hexdigest())).id
    with store.bind_workspace(INDEX_WORKSPACE_ID), store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        hold = paid_usage.reserve_call("openai", maximum, count=requests, conn=conn)
        job = conn.execute("""INSERT INTO rolewatch_index.description_batches
                     (input_file_id,hold_day,hold_dollars,step_digest,reading_digest,items,endpoint,provider)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                           (file_id, hold[1], maximum, step_digest,
                            ai_steps.reading_digests([description_facts.LOCATION_STEP])[description_facts.LOCATION_STEP],
                            Jsonb(items), description_facts.LOCATION_ENDPOINT, provider)).fetchone()
    dispatch(client, job, claim_id)
    event("index_location_batch_submitted", reads=len(items), requests=requests, hold_usd=float(maximum))
    return len(items)


def dispatch(client, job, claim_id):
    """Recover an accepted create by its unique input file when the response was lost."""
    if job["attempted_at"]:
        batch = next((item for item in client.batches.list(limit=100)
                      if item.input_file_id == job["input_file_id"]), None)
        if batch:
            with store.db(control=True) as conn:
                index_store.renew_description_facts(conn, claim_id)
                conn.execute("UPDATE rolewatch_index.description_batches SET batch_id=%s WHERE id=%s",
                             (batch.id, job["id"]))
            return
        with store.db(control=True) as conn:
            # An ambiguous create may have succeeded. Give it the whole completion window before retrying.
            if not conn.execute("SELECT %s < now() - interval '25 hours' AS stale",
                                (job["attempted_at"],)).fetchone()["stale"]:
                return

    with store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        conn.execute("UPDATE rolewatch_index.description_batches SET attempted_at=now() WHERE id=%s", (job["id"],))
    options = create_options(job["provider"], "output_expires_after", "rolewatch-batch-" + job["input_file_id"])
    try:
        batch = client.batches.create(input_file_id=job["input_file_id"], endpoint=job["endpoint"], completion_window="24h",
                                      **options)
    except APIStatusError as error:
        if error.status_code in {400, 401, 402, 403, 404, 422, 429}:
            # The provider rejected the request before it could start paid inference.
            finish(job, claim_id, {}, Decimal(0), 0, 0)
        raise
    with store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        conn.execute("UPDATE rolewatch_index.description_batches SET batch_id=%s WHERE id=%s",
                     (batch.id, job["id"]))


@dataclass(frozen=True)
class ResultUsage:
    cost: Decimal | None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    written_tokens: int = 0
    reported: bool = False


def result_usage(row, *, chat=False):
    """Price the provider's usage. Leave an unknown amount for settlement to price at its hold."""
    body = (row.get("response") or {}).get("body") or {}
    raw = body.get("usage")
    if not raw:
        if (row.get("error") or {}).get("code") in {"batch_expired", "batch_cancelled"}:
            return ResultUsage(Decimal(0))
        return None

    if chat:
        details = raw.get("prompt_tokens_details") or {}
        input_tokens, output_tokens = raw["prompt_tokens"], raw["completion_tokens"]
        cached, written = details.get("cached_tokens") or 0, details.get("cache_write_tokens") or 0
    else:
        tokens = paid_usage.response_usage(raw)
        details = tokens["input_token_details"]
        input_tokens, output_tokens = tokens["input_tokens"], tokens["output_tokens"]
        cached, written = details["cache_read"], details["cache_creation"]
    cost = paid_usage.openai_batch_cost(body["model"], input_tokens, output_tokens, cached=cached, written=written)
    return ResultUsage(cost, input_tokens, output_tokens, cached, written, reported=True)


def holding_lease(lines, claim_id):
    """Yield the lines, renewing the lease while grounding tens of thousands of readings outlasts its five minutes."""
    renewed_at = monotonic()
    for line in lines:
        if monotonic() - renewed_at >= RENEW_SECONDS:
            with store.db(control=True) as conn:
                index_store.renew_description_facts(conn, claim_id)
            renewed_at = monotonic()
        yield line


def reply_reading(body, *, chat):
    """The location reading in one batch reply, or None when it has none that validates."""
    if chat:
        choices = body.get("choices") or []
        text = choices[0]["message"].get("content") if choices and choices[0]["finish_reason"] == "stop" else None
    else:
        text = paid_usage.response_text(body)
    try:
        return description_facts.LocationReading.model_validate_json(text) if text else None
    except ValidationError:
        return None


def batch_cost(items, usage, status):
    """The batch's cost and how many of its requests were priced at their hold. Validation failure runs zero requests.
    Else the hold stands for missing or unpriced usage. A posting that followed another's request costs nothing."""
    total, assumed = Decimal(0), 0
    for key, ref in items.items():
        if len(ref) > 3:
            continue
        priced = usage[key].cost if key in usage else Decimal(0) if status == "failed" else None
        if priced is None:
            assumed += 1
            priced = Decimal(ref[2])
        total += priced
    return total, assumed


def collect(client, job, claim_id):
    if job["batch_id"] is None:
        dispatch(client, job, claim_id)
        return False
    batch = client.batches.retrieve(job["batch_id"])
    if batch.status not in TERMINAL:
        return False

    facts, usage = {}, {}
    items = job["items"]
    # A posting that follows another's read of its description is grounded from that reply.
    followers = {}
    for key, ref in items.items():
        followers.setdefault(ref[3] if len(ref) > 3 else key, []).append(key)
    chat = job["endpoint"] == CHAT_ENDPOINT
    with store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        postings = index_store.postings_for_facts(conn, (tuple(ref[:2]) for ref in items.values()))
    for file_id in (batch.output_file_id, batch.error_file_id):
        if not file_id:
            continue
        try:
            lines = client.files.content(file_id).text.splitlines()
        except NotFoundError:
            continue
        for line in holding_lease(lines, claim_id):
            store.check_worker_stopping()
            row = json.loads(line)
            key = row.get("custom_id")
            if key not in items or key in usage:
                continue
            body = (row.get("response") or {}).get("body") or {}
            if result := result_usage(row, chat=chat):
                usage[key] = result
            if (reading := reply_reading(body, chat=chat)) is None:
                continue
            for reader in followers.get(key, ()):
                posting = postings.get(tuple(items[reader][:2]))
                if posting is not None and description_facts.read_key(posting) == reader:
                    facts[reader] = (description_facts.ground(reading, posting["description"])[0],
                                     description_facts.kept_reading(reading, posting["description"]))
    total, assumed_reads = batch_cost(items, usage, batch.status)
    finish(job, claim_id, facts, total, sum(item.input_tokens for item in usage.values()),
           sum(item.output_tokens for item in usage.values()))
    event("index_location_batch_finished", status=batch.status, endpoint=job["endpoint"], seen=len(facts),
          reads=len(items), paid_reads=sum(item.reported for item in usage.values()),
          cache_hit_reads=sum(item.cached_tokens > 0 for item in usage.values()), assumed_reads=assumed_reads,
          cost_usd=float(total))
    return batch.status


def finish(job, claim_id, facts, cost, input_tokens, output_tokens):
    with store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        step_digest, reading_digest = job["step_digest"], job["reading_digest"]
        for page in batched(facts.items(), 500):
            with conn.pipeline():
                for key, (posting, reading) in page:
                    saved = (reading_digest, reading) if reading_digest else None
                    store.save_posting_facts(step_digest, key, posting, saved, conn=conn)
        call = INDEX_WORKSPACE_ID, job["hold_day"], "openai", job["hold_dollars"], (BUDGET, job["hold_dollars"])
        paid_usage.record_usage(call, estimated_dollars=cost, input_tokens=input_tokens, output_tokens=output_tokens,
                                conn=conn)
        conn.execute("DELETE FROM rolewatch_index.read_input_tokens WHERE step_digest=%s AND read_digest=ANY(%s)",
                     (step_digest, list(job["items"])))
        conn.execute("DELETE FROM rolewatch_index.description_batches WHERE id=%s", (job["id"],))
        # Renew again so the next step starts with a fresh lease.
        index_store.renew_description_facts(conn, claim_id)
