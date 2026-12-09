"""Submit and settle the index's asynchronous location reads."""
import json
from decimal import Decimal
from itertools import chain, islice

from openai import APIStatusError, NotFoundError
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from . import description_facts, index_store, paid_usage, store
from .config import INDEX_WORKSPACE_ID
from .telemetry import event

BUDGET = "index_facts"
ENDPOINT = "/v1/chat/completions"
TERMINAL = {"completed", "failed", "expired", "cancelled"}
EXPIRY = {"anchor": "created_at", "seconds": 7 * 86400}
MAX_REQUESTS = 50_000
MAX_BYTES = 180_000_000


def pending(conn):
    return conn.execute("SELECT * FROM rolewatch_index.description_batches WHERE singleton").fetchone()


def request(key, posting):
    """One batch line and the most it can cost."""
    body = description_facts.location_batch_request(posting)
    line = (json.dumps({"custom_id": key, "method": "POST", "url": ENDPOINT, "body": body},
                       ensure_ascii=False) + "\n").encode()
    # Serialized bytes bound text tokens and include the schema. Allow for provider-side chat framing.
    tokens = len(line) + 1024
    return line, paid_usage.openai_batch_cost(body["model"], tokens, body["max_completion_tokens"], written=tokens)


def minimum_cost():
    """The least a single read can hold: the request for an empty posting, with its prompt, schema and read digest."""
    return request("0" * 64, {"title": "", "description": ""})[1]


def submit(client, step_digest, backlogs, claim_id):
    """Upload public posting text and persist the hold before asking OpenAI to start the batch. Returns how many
    reads the batch holds, which is none when the day's budget has no room for the first one."""
    with store.db(control=True) as conn:
        dollars = paid_usage.remaining_index_budget(conn)
    items, content, maximum = {}, bytearray(), Decimal(0)
    candidates = chain.from_iterable(backlog.items() for backlog in backlogs)
    minimum = minimum_cost()
    while len(items) < MAX_REQUESTS and dollars - maximum >= minimum and (page := list(islice(candidates, 250))):
        store.check_worker_stopping()
        with store.db(control=True) as conn:
            index_store.renew_description_facts(conn, claim_id)
            postings = index_store.postings_for_facts(conn, (ref for _, ref in page), active=True)
            # The scan ran without the lease, so another process may have read some of these since.
            read = index_store.saved_reads(conn, step_digest, [key for key, _ in page])
        for key, ref in page:
            if ref not in postings or key in read:
                continue
            line, cost = request(key, postings[ref])
            if maximum + cost > dollars or len(content) + len(line) > MAX_BYTES:
                continue
            content.extend(line)
            maximum += cost
            items[key] = [*ref, str(cost)]
            if len(items) == MAX_REQUESTS:
                break
    if not items:
        return 0
    file_id = client.files.create(file=("location.jsonl", bytes(content)), purpose="batch", expires_after=EXPIRY).id
    with store.bind_workspace(INDEX_WORKSPACE_ID), store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        hold = paid_usage.reserve_call("openai", maximum, count=len(items), conn=conn)
        conn.execute("""INSERT INTO rolewatch_index.description_batches
                     (input_file_id,hold_day,hold_dollars,step_digest,items) VALUES (%s,%s,%s,%s,%s)""",
                     (file_id, hold[1], maximum, step_digest, Jsonb(items)))
        job = pending(conn)
    dispatch(client, job, claim_id)
    event("index_location_batch_submitted", reads=len(items), hold_usd=float(maximum))
    return len(items)


def dispatch(client, job, claim_id):
    """Recover an accepted create by its unique input file when the response was lost."""
    if job["attempted_at"]:
        batch = next((item for item in client.batches.list(limit=100)
                      if item.input_file_id == job["input_file_id"]), None)
        if batch:
            with store.db(control=True) as conn:
                index_store.renew_description_facts(conn, claim_id)
                conn.execute("UPDATE rolewatch_index.description_batches SET batch_id=%s WHERE singleton", (batch.id,))
            return
        with store.db(control=True) as conn:
            # An ambiguous create may have succeeded. Give it the whole completion window before retrying.
            if not conn.execute("SELECT %s < now() - interval '25 hours' AS stale",
                                (job["attempted_at"],)).fetchone()["stale"]:
                return

    with store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        conn.execute("UPDATE rolewatch_index.description_batches SET attempted_at=now() WHERE singleton")
    try:
        batch = client.batches.create(input_file_id=job["input_file_id"], endpoint=ENDPOINT, completion_window="24h",
                                      output_expires_after=EXPIRY)
    except APIStatusError as error:
        if error.status_code in {400, 401, 403, 404, 422, 429}:
            # The provider rejected the request before it could start paid inference.
            finish(job, claim_id, {}, Decimal(0), 0, 0)
        raise
    with store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        conn.execute("UPDATE rolewatch_index.description_batches SET batch_id=%s WHERE singleton", (batch.id,))


def collect(client, job, claim_id):
    if job["batch_id"] is None:
        dispatch(client, job, claim_id)
        return False
    batch = client.batches.retrieve(job["batch_id"])
    if batch.status not in TERMINAL:
        return False

    facts, usage = {}, {}
    items = job["items"]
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
        for line in lines:
            store.check_worker_stopping()
            row = json.loads(line)
            key = row.get("custom_id")
            if key not in items or key in usage:
                continue
            body = (row.get("response") or {}).get("body") or {}
            if tokens := body.get("usage"):
                details = tokens.get("prompt_tokens_details") or {}
                cost = paid_usage.openai_batch_cost(
                    body["model"], tokens["prompt_tokens"], tokens["completion_tokens"],
                    cached=details.get("cached_tokens") or 0, written=details.get("cache_write_tokens") or 0)
                usage[key] = (cost if cost is not None else Decimal(items[key][2]),
                              tokens["prompt_tokens"], tokens["completion_tokens"])
            elif (row.get("error") or {}).get("code") in {"batch_expired", "batch_cancelled"}:
                usage[key] = (Decimal(0), 0, 0)
            choices = body.get("choices") or []
            posting = postings.get(tuple(items[key][:2]))
            if posting is None or description_facts.read_key(posting) != key or not choices:
                continue
            message = choices[0]["message"]
            if choices[0]["finish_reason"] == "stop" and message.get("content"):
                try:
                    reading = description_facts.LocationReading.model_validate_json(message["content"])
                except ValidationError:
                    continue
                facts[key], _ = description_facts.ground(reading, posting["description"])
    # Validation failure runs zero requests. Else assume the hold for any missing usage on a terminal batch.
    total = sum((usage[key][0] if key in usage else Decimal(0) if batch.status == "failed" else Decimal(ref[2])
                 for key, ref in items.items()), Decimal(0))
    finish(job, claim_id, facts, total, sum(item[1] for item in usage.values()), sum(item[2] for item in usage.values()))
    event("index_location_batch_finished", status=batch.status, seen=len(facts), cost_usd=float(total))
    return batch.status


def finish(job, claim_id, facts, cost, input_tokens, output_tokens):
    with store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        for key, posting in facts.items():
            store.save_posting_facts(job["step_digest"], key, posting, conn=conn)
        hold = BUDGET, job["hold_day"], job["hold_dollars"]
        call = INDEX_WORKSPACE_ID, job["hold_day"], "openai", job["hold_dollars"], hold
        paid_usage.record_usage(call, estimated_dollars=cost, input_tokens=input_tokens, output_tokens=output_tokens,
                                conn=conn)
        conn.execute("DELETE FROM rolewatch_index.description_batches WHERE singleton")
