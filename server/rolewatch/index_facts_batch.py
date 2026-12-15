"""Submit and settle the index's asynchronous location reads."""
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from itertools import batched, islice
from time import monotonic

from openai import APIStatusError, NotFoundError
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ValidationError

from . import ai_route, ai_steps, description_facts, index_store, paid_usage, store
from .config import INDEX_WORKSPACE_ID
from .telemetry import event

BUDGET = "index_facts"
DAILY_USD = Decimal("1")  # Within the background share, including active batch holds.
# Pending batches from schema 67 cite only description text. Retire this decoder
# when the last outgoing batch has settled, including pre-dispatch reservations.
DESCRIPTION_ONLY = "eafa08a345cca1d5bbcd92459ad8c1d204bf87f89a8592a769251355e385109e"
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
    """One batch line and its hold at the highest input rate and maximum output."""
    body = read_body(posting, provider)
    cost = paid_usage.response_maximum_cost(body, input_tokens) * paid_usage.OPENAI_BATCH_RATE
    line = (json.dumps({"custom_id": key, "method": "POST", "url": description_facts.LOCATION_ENDPOINT,
                        "body": body}, ensure_ascii=False) + "\n").encode()
    return line, cost


def remaining(conn):
    return paid_usage.remaining_daily(conn, INDEX_WORKSPACE_ID, datetime.now(UTC).date(), BUDGET, DAILY_USD)


def minimum_cost():
    """The maximum output alone is a lower bound on any hold."""
    model = description_facts.LOCATION_MODEL.split(":", 1)[1]
    return paid_usage.openai_batch_cost(model, 0, description_facts.LOCATION_OUTPUT_LIMIT)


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
        slice_left = remaining(conn)
        dollars = min(slice_left, paid_usage.remaining_background(conn))
        if dollars < minimum:
            event("index_facts_idle", reason="budget_spent", scope=BUDGET if dollars == slice_left else "shared")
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
    budget_limited = False
    candidates = ((key, ref) for backlog in backlogs for key, ref in backlog.items() if key not in in_flight)
    with ThreadPoolExecutor(max_workers=COUNT_CONCURRENCY) as counters:
        while requests < max_requests and dollars - maximum >= minimum and (page := list(islice(candidates, 250))):
            store.check_worker_stopping()
            keys = [key for key, _ in page]
            with store.db(control=True) as conn:
                index_store.renew_description_facts(conn, claim_id)
                postings = index_store.postings_for_facts(conn, (ref for _, ref in page), active=True, board=True)
                # The selection ran without the lease, so another process may have read some of these since.
                read = index_store.saved_reads(conn, step_digest, keys)
                counted = index_store.counted_input_tokens(conn, step_digest, keys)
            ready = [(key, ref, postings[ref]) for key, ref in page if ref in postings and key not in read]
            uncounted = [(key, posting) for key, _, posting in ready if key not in counted]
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
                if counted.get(key) is None:
                    continue
                line, cost = request(key, posting, counted[key], provider)
                if maximum + cost > dollars or len(content) + len(line) > max_bytes:
                    # A smaller read later in the page may still fit. The rest wait for the next selection.
                    budget_limited |= maximum + cost > dollars
                    full = True
                    continue
                content.extend(line)
                maximum += cost
                items[key] = [*ref, str(cost)]
                requests += 1
                if requests == max_requests:
                    full = True
                    break
            if full:
                break
    if not items:
        if budget_limited:
            event("index_facts_idle", reason="budget_spent", scope=BUDGET if dollars == slice_left else "shared")
        elif not in_flight:
            event("index_facts_idle", reason="nothing_fit", due=sum(map(len, backlogs)))
        return 0
    file_id = client.files.create(file=("location.jsonl", bytes(content)), purpose="batch",
                                  **create_options(provider, "expires_after", "rolewatch-file-" + sha256(content).hexdigest())).id
    with store.bind_workspace(INDEX_WORKSPACE_ID), store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        with paid_usage.daily_budget(BUDGET, DAILY_USD):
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


def result_usage(row):
    """Price the provider's usage. Leave an unknown amount for settlement to price at its hold."""
    body = (row.get("response") or {}).get("body") or {}
    raw = body.get("usage")
    if not raw:
        if (row.get("error") or {}).get("code") in {"batch_expired", "batch_cancelled"}:
            return ResultUsage(Decimal(0))
        return None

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


class DescriptionOption(BaseModel):
    mode: description_facts.WorkArrangement
    hiring_area: description_facts.Places
    worksites: list[str]
    attendance: str | None
    zone_words: str | None
    quote: description_facts.Quote
    area_quote: description_facts.Quote | None = None


class DescriptionOnlyReading(BaseModel):
    work_options: list[DescriptionOption]


def reply_reading(body, *, schema):
    """Decode with the submitting release's format, even across a worker restart."""
    text = paid_usage.response_text(body)
    try:
        return schema.model_validate_json(text) if text else None
    except ValidationError:
        return None


def batch_facts(posting, reading, key):
    """Keep the original paid answer and key. An old answer has no board evidence
    and must never satisfy the joint reader."""
    legacy = isinstance(reading, DescriptionOnlyReading)
    step = description_facts.STEP if legacy else description_facts.LOCATION_STEP
    if description_facts.read_key(posting, step) != key:
        raise RuntimeError("Location batch evidence changed. Keeping its pending reservation.")
    if not legacy:
        return description_facts.facts_to_save(posting, reading, step)
    options = []
    for item in reading.work_options:
        area = description_facts.countries(item.hiring_area, parts=True)
        options.append(description_facts.LocationOption(
            **item.model_dump(exclude={"hiring_area"}), countries=[], area_basis=None,
            hiring_area=["anywhere"] if area == "anywhere" else area, zone_quote=item.quote))
    description = posting["description"]
    facts, _ = description_facts.ground(description_facts.LocationReading(work_options=options), description)
    return facts, description_facts.kept_reading(reading, description)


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


def batch_postings(conn, items, *, board):
    """A merge can move a submitted version before the provider answers."""
    refs = {tuple(ref[:2]) for ref in items.values()}
    found = index_store.postings_for_facts(conn, refs, board=board)
    if missing := refs - found.keys():
        moved = {row["version"]: (row["opening_id"], row["version"]) for row in conn.execute(
            "SELECT opening_id,version FROM rolewatch_index.version_board_facts WHERE version=ANY(%s)",
            ([version for _, version in missing],))}
        if moved:
            postings = index_store.postings_for_facts(conn, moved.values(), board=board)
            found.update({ref: postings[moved[ref[1]]] for ref in missing if ref[1] in moved})
    return found


def collect(client, job, claim_id):
    step = description_facts.LOCATION_STEP
    description_only = job["reading_digest"] in (None, DESCRIPTION_ONLY)
    if not description_only and job["reading_digest"] != ai_steps.reading_digests([step])[step]:
        raise RuntimeError("Unknown location batch format. Leaving the reservation pending for a compatible worker.")
    schema = DescriptionOnlyReading if description_only else description_facts.LocationReading
    if job["batch_id"] is None:
        dispatch(client, job, claim_id)
        return False
    batch = client.batches.retrieve(job["batch_id"])
    if batch.status not in TERMINAL:
        return False

    facts, usage = {}, {}
    items = job["items"]
    # Only the outgoing reader can have several saved keys for one request.
    followers = {}
    for key, ref in items.items():
        followers.setdefault(ref[3] if len(ref) > 3 else key, []).append(key)
    with store.db(control=True) as conn:
        index_store.renew_description_facts(conn, claim_id)
        postings = batch_postings(conn, items, board=not description_only)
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
            if result := result_usage(row):
                usage[key] = result
            if (reading := reply_reading(body, schema=schema)) is None:
                continue
            for reader in followers.get(key, ()):
                ref = tuple(items[reader][:2])
                if ref not in postings:
                    raise RuntimeError("Missing posting for a paid location read. Keeping its pending reservation.")
                facts[reader] = batch_facts(postings[ref], reading, reader)
    total, assumed_reads = batch_cost(items, usage, batch.status)
    finish(job, claim_id, facts, total, sum(item.input_tokens for item in usage.values()),
           sum(item.output_tokens for item in usage.values()))
    event("index_location_batch_finished", step=step, status=batch.status, endpoint=job["endpoint"], seen=len(facts),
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
                    store.save_posting_facts(step_digest, key, posting, saved, conn=conn, replace=False)
        call = INDEX_WORKSPACE_ID, job["hold_day"], "openai", job["hold_dollars"], (BUDGET, job["hold_dollars"])
        paid_usage.record_usage(call, estimated_dollars=cost, input_tokens=input_tokens, output_tokens=output_tokens,
                                conn=conn)
        conn.execute("DELETE FROM rolewatch_index.read_input_tokens WHERE step_digest=%s AND read_digest=ANY(%s)",
                     (step_digest, list(job["items"])))
        conn.execute("DELETE FROM rolewatch_index.description_batches WHERE id=%s", (job["id"],))
        # Renew again so the next step starts with a fresh lease.
        index_store.renew_description_facts(conn, claim_id)
