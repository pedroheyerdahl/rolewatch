"""Embed posting versions and rank open index openings against a Search Brief."""
import heapq
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import ContextVar, copy_context
from functools import cache
from hashlib import sha256
from itertools import batched, islice
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic

from openai import OpenAIError
from psycopg import sql
from psycopg.errors import QueryCanceled

from . import description_facts, index_store, index_text, index_version
from .ai_steps import digests
from .config import INDEX_WORKSPACE_ID, daily_ceilings
from .content_hash import digest
from .criteria import stage_brief
from .eligibility import check, location_keys, search_keys
from .index_version import BOARD_FACTS_REVISION, embedding_input, posting_text as opening_text
from .posting_facts import Fact, merge, with_location_read
from .paid_usage import PaidUsageLimit, bind_provider_claim_check, daily_budget, invoke_embedding, provider_observer
from .store import bind_workspace, connect, current_conninfo, current_workspace_id, db, saved_reply, save_reply
from .telemetry import event, failure_reason

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 512
EMBEDDING_BATCH = 128
# Pages embedded at once. One request at a time embedded about 1,000 openings a minute.
EMBEDDING_CONCURRENCY = 8
# UTF-8 byte limits bound tokens for a single input and a provider request.
EMBEDDING_REQUEST_BYTES = 280_000
BRIEF_TEXT = "{title}\n{skills}"
EMBEDDING_STEP = "index_embedding"
# The daily_budgets name embedding calls count under.
EMBEDDING_BUDGET = "index_embedding"
QUERY_STEP = "index_match"
MATCH_PAGE = 250
# 2,000 kept about 166 of 193 strong positives on the 2026-12-11 recall check, against 159 at 1,000 (owner's choice).
MATCH_CANDIDATES = 2000
# How long one match ranks before it screens the candidates it found. With current location keys ranking takes
# seconds; without them it can walk the whole index (5 hours on 2026-12-14, holding one snapshot that blocked vacuum).
MATCH_SECONDS = 300
_deadline = ContextVar("match_deadline", default=None)


class RankingCut(Exception):
    """Ranking reached the match's deadline."""

OPEN_POSTINGS = """
    SELECT o.id, v.version, v.posting, v.embedding_key
    FROM rolewatch_index.openings o
    JOIN rolewatch_index.posting_versions v
        ON (v.opening_id, v.version) = (o.id, o.current_version)
    WHERE o.state = 'open'
"""

# Keys follow the rules and the facts they read: the saved board facts' revision, the rules and the reader helpers
# the rules call on worksite labels (which change keys without changing saved facts).
KEYS_CODE_REVISION = sha256("\n".join([
    BOARD_FACTS_REVISION, *(sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
                            for name in ("eligibility.py", "posting_facts.py", "boards/facts.py", "countries.py",
                                         "countries.json", "city_countries.json", "utc_offsets.json")),
]).encode()).hexdigest()


@cache
def location_keys_revision():
    # Detail reads supply residence and attendance requirements. A new detail digest may remove the only cached
    # evidence for one of those requirements, even when the location step and its saved facts are unchanged.
    return sha256("\n".join([KEYS_CODE_REVISION, *fact_steps()]).encode()).hexdigest()


# Keys count only while they match what the check sees in the same snapshot: the rules, the board reader, and every
# saved location and detail read of the posting's text. A scan saw every read saved by a transaction older than
# its snapshot horizon. A read beyond both the last complete scan and the key's own scan makes the key stale.
# Postings share a few thousand key lists, so a search compares its own keys with each list once, before it ranks.
CURRENT_KEYS = """FROM rolewatch_index.location_keys k
    WHERE (k.opening_id, k.version) = (p.id, p.version) AND k.opening_id <> ALL(%(stale)s::bigint[])"""
KEY_LISTS = """
    SELECT COALESCE(array_agg(id), '{}') AS current_lists,
           COALESCE(array_agg(id) FILTER (WHERE NOT keys && %(search_keys)s::text[]), '{}') AS excluded_lists,
           COALESCE(array_agg(id) FILTER (WHERE confirmed && %(search_keys)s::text[]), '{}') AS confirmed_lists
    FROM rolewatch_index.location_key_lists WHERE revision = %(revision)s
"""
# A posting is kept unless its current keys, computed from the facts the check reads, leave out the search's keys.
# A posting with no current keys is always kept.
KEPT_BY_LOCATION = f"""NOT EXISTS (
    SELECT {CURRENT_KEYS} AND k.list_id = ANY(%(excluded_lists)s::uuid[])
)"""
# A posting is confirmed when its current confirmed keys (eligibility.confirmed_keys) hold one of the search's keys.
# A confirmed posting is always a kept one.
CONFIRMED_BY_LOCATION = f"""EXISTS (
    SELECT {CURRENT_KEYS} AND k.list_id = ANY(%(confirmed_lists)s::uuid[])
)"""

UNEMBEDDED = sql.SQL("""
    SELECT p.id
    FROM ({postings}) p
    LEFT JOIN rolewatch_index.embeddings e ON e.text_digest = p.embedding_key AND e.model = %(model)s
    WHERE p.id NOT IN (SELECT unnest(%(excluded)s::bigint[]))
      AND {kept} AND e.embedding IS NULL
    ORDER BY p.id
""").format(postings=sql.SQL(OPEN_POSTINGS), kept=sql.SQL(KEPT_BY_LOCATION))

# The open current versions a search may rank, or only the confirmed ones.
POOL = """
    SELECT p.id, p.embedding_key FROM ({postings}) p
    WHERE p.id <> ALL(%(excluded)s::bigint[]) AND {location}
"""
ELIGIBLE = sql.SQL(POOL).format(postings=sql.SQL(OPEN_POSTINGS), location=sql.SQL(KEPT_BY_LOCATION))
CONFIRMED = sql.SQL(POOL).format(postings=sql.SQL(OPEN_POSTINGS), location=sql.SQL(CONFIRMED_BY_LOCATION))

# One query vector's nearest embedded texts among the eligible openings, read in distance order from the HNSW index
# (ann_index()) and kept only while an eligible opening carries the text. The index reads the cast to the
# embedding's dimensions; without it, the same query sorts every embedding exactly.
# Keep the eligibility predicate correlated on the HNSW path. Pulling it up into a join let PostgreSQL pick a
# full openings and versions scan and sort for each title, even at a depth of ten.
NEAREST = """
    WITH nearest AS MATERIALIZED (
        SELECT e.text_digest, e.embedding::halfvec({dims}) <=> %(vector)s::halfvec({dims}) AS distance
        FROM rolewatch_index.embeddings e
        WHERE e.model = {model} AND EXISTS (
            SELECT FROM ({eligible}) p WHERE p.embedding_key = e.text_digest {eligibility_offset}
        )
        ORDER BY (e.embedding::halfvec({dims}) <=> %(vector)s::halfvec({dims})) {exact}
        LIMIT %(depth)s
    )
    SELECT p.id, n.text_digest, n.distance FROM nearest n JOIN ({eligible}) p ON p.embedding_key = n.text_digest
"""
# How many embedded texts the eligible pool holds, which a pass that ends short must have read.
EMBEDDED_TEXTS = """
    SELECT count(*) AS n FROM rolewatch_index.embeddings e
    WHERE e.model = {model} AND EXISTS (SELECT FROM ({eligible}) p WHERE p.embedding_key = e.text_digest)
"""
# The confirmed openings, best first by 1 minus the least distance to any query vector, ties by ID: the order
# `ranked` yields. A search's confirmed openings are few beside the whole index, so one exact pass scores them all
# faster than a graph scan per vector filtered to them.
CONFIRMED_SCORES = """
    SELECT p.id, 1 - min(e.embedding <=> q.vector) AS score
    FROM ({confirmed}) p
    JOIN rolewatch_index.embeddings e ON e.text_digest = p.embedding_key AND e.model = {model}
    CROSS JOIN unnest(%(vectors)s::halfvec({dims})[]) q(vector)
    GROUP BY p.id
    ORDER BY score DESC, p.id
"""
# How far ahead a confirmed opening ranks: as if it were this much closer, in cosine similarity, to the brief. Facts
# that leave the location open mostly belong to on-site jobs elsewhere, so they rank behind equally close confirmed
# ones, never in place of them. Set on the 2026-12-11 recall check over the 2.1M-opening index (193 strong positives,
# 5 accounts): 0.14 kept the most at the cut while the confirmed openings scored below the candidates it reads still
# rank behind them.
CONFIRMED_BOOST = .14
# The first nearest depth per vector, as a multiple of the candidates the match fills. Each deeper pass reads
# DEEPEN times as far, while the check still needs candidates.
FIRST_DEPTH = 2
DEEPEN = 2
# Iterative scans keep reading the graph past ef_search until the filtered pool fills the depth. The tuple cap does
# not bind. The memory budget (work_mem times scan_mem_multiplier, 256 MB per scan) holds about 0.4M visited
# tuples per 64 MB on prod embeddings; a scan it still ends early comes back short, which `ranked` redoes exactly.
# A search's key lists run to thousands. PostgreSQL hashes them only in a plan made for their values.
ANN_SEARCH = {"hnsw.ef_search": "400", "hnsw.iterative_scan": "strict_order", "hnsw.max_scan_tuples": "2000000000",
              "hnsw.scan_mem_multiplier": "4", "work_mem": "64MB", "plan_cache_mode": "force_custom_plan"}

def embedding_model():
    return f"{EMBEDDING_MODEL}:{EMBEDDING_DIMENSIONS}:{index_version.EMBEDDING_TEXT_CHARS}"


def query_vectors(brief, *, include_titles=False):
    brief = stage_brief(brief, "index_match")
    titles, skills = brief.get("titles", []), "\n".join(brief.get("skills", []))
    targets = titles or [""]
    texts = [BRIEF_TEXT.format(title=title, skills=skills).strip() for title in targets]
    if include_titles:
        texts = titles + texts
    if not any(texts):
        return []
    if current_workspace_id() in (None, INDEX_WORKSPACE_ID) or provider_observer.get() is not None:
        return embed(texts, step=QUERY_STEP)[0]
    step = digest([QUERY_STEP, EMBEDDING_MODEL, EMBEDDING_DIMENSIONS])
    key = digest([embedding_input(text) for text in texts])
    if reply := saved_reply(step, key):
        return reply["vectors"]
    vectors, _ = embed(texts, step=QUERY_STEP)
    save_reply(step, key, {"vectors": vectors})
    return vectors


def _embedding_batches(texts):
    batch, size = [], 0
    for text in texts:
        text = embedding_input(text)
        length = len(text.encode())
        if size + length > EMBEDDING_REQUEST_BYTES:
            yield batch
            batch, size = [], 0
        batch.append(text)
        size += length
    if batch:
        yield batch


def embed(texts, *, step=EMBEDDING_STEP):
    vectors, cost = [], Decimal(0)
    for batch in _embedding_batches(texts):
        embedded, amount = invoke_embedding(EMBEDDING_MODEL, batch, dimensions=EMBEDDING_DIMENSIONS, step=step)
        vectors.extend(embedded)
        cost += amount
    return vectors, cost


def vector_text(vector):
    return "[" + ",".join(map(str, vector)) + "]"


def _versions_to_embed(conn, work, model):
    """The current versions of these queued openings that lack an embedding."""
    return index_text.describe(conn, conn.execute(f"""
        SELECT o.id,v.embedding_key,v.posting,vt.body AS description_body
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        {index_text.TEXT_JOIN}
        WHERE o.state='open' AND o.id = ANY(%(ids)s) AND NOT EXISTS (
            SELECT FROM rolewatch_index.embeddings e WHERE e.text_digest=v.embedding_key AND e.model=%(model)s
        )
        ORDER BY o.id
    """, {"ids": [entry["opening_id"] for entry in work], "model": model}))


def embed_openings(check_cancelled):
    """Fill missing current embeddings for the queued open postings, saving each request before advancing. A page a
    stop or a failure cut short stays queued."""
    if not daily_ceilings(datetime.now(UTC).date())[1]:
        return 0

    before, total, error = index_store.NEWEST_WORK, 0, None
    model = embedding_model()
    pending = set()
    with (bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(None), daily_budget(EMBEDDING_BUDGET),
          ThreadPoolExecutor(max_workers=EMBEDDING_CONCURRENCY) as pool):
        with db(control=True) as conn:
            index_store.queue_all_on_change(conn, "embeddings", model)
        while error is None:
            check_cancelled()
            with db(control=True) as conn:
                if not (work := index_store.opening_work(conn, "embeddings", EMBEDDING_BATCH, before)):
                    break
                before = work[-1]["id"]
                if not (page := _versions_to_embed(conn, work, model)):
                    index_store.finish_opening_work(conn, "embeddings", work)
            if page:
                pending.add(pool.submit(copy_context().run, _embed_page, page, work, model, check_cancelled))
            if len(pending) >= EMBEDDING_CONCURRENCY:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                total, error = _settle_pages(done, total, error)
        # Pages are independent and saved as they finish, so the ones in flight complete even after a stop.
        total, error = _settle_pages(wait(pending)[0], total, error)
    if isinstance(error, PaidUsageLimit):
        event("index_embedding_deferred", reason=error.reason, embedded=total)
    elif error:
        event("index_embedding_failed", level="warn", reason=failure_reason(error), embedded=total)
    return total


def _embed_page(page, work, model, check_cancelled):
    """Embed one page's missing versions, saving each request as it returns.

    Returns how many it saved and the budget or provider error that cut it short, if any."""
    rows = {row["embedding_key"]: row["posting"] for row in page}
    keys = list(rows)
    texts = [opening_text(posting, index_version.EMBEDDING_TEXT_CHARS) for posting in rows.values()]
    offset = 0
    for batch in _embedding_batches(texts):
        check_cancelled()
        try:
            vectors, _ = invoke_embedding(EMBEDDING_MODEL, batch, dimensions=EMBEDDING_DIMENSIONS, step=EMBEDDING_STEP)
        except (PaidUsageLimit, OpenAIError) as exc:
            return offset, exc
        check_cancelled()
        end = offset + len(batch)
        with db(control=True) as conn, conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO rolewatch_index.embeddings (text_digest, model, embedding)
                VALUES (%s, %s, %s::halfvec)
                ON CONFLICT DO NOTHING
            """, [(key, model, vector_text(vector))
                  # Pages that share a text insert the same keys, so insert in key order to never deadlock.
                  for key, vector in sorted(zip(keys[offset:end], vectors, strict=True), key=lambda pair: pair[0])])
        offset = end
    with db(control=True) as conn:
        index_store.finish_opening_work(conn, "embeddings", work)
    return offset, None


def _settle_pages(done, total, error):
    """Add the pages that finished. The first budget or provider error stops the pass, as it always has."""
    for future in done:
        saved, stopped_by = future.result()
        total += saved
        error = error or stopped_by
    return total, error


def nearest_query(dimensions, *, exact=False):
    return sql.SQL(NEAREST).format(dims=sql.Literal(dimensions), model=sql.Literal(embedding_model()),
                                   eligible=ELIGIBLE, exact=sql.SQL("+ 0" if exact else ""),
                                   eligibility_offset=sql.SQL("" if exact else "OFFSET 0"))


def bounded(conn, query, params):
    """A ranking query's rows, within the match's deadline. A statement the deadline cancels rolls back only its
    savepoint, so the snapshot still reads the candidates found before it."""
    if (deadline := _deadline.get()) is None:
        return conn.execute(query, params).fetchall()
    if (remaining := deadline - monotonic()) <= 0:
        raise RankingCut
    try:
        with conn.transaction():
            previous = conn.execute("SELECT current_setting('statement_timeout') AS value").fetchone()["value"]
            conn.execute("SELECT set_config('statement_timeout', %s, true)", (f"{max(1, round(remaining * 1000))}ms",))
            rows = conn.execute(query, params).fetchall()
            conn.execute("SELECT set_config('statement_timeout', %s, true)", (previous,))
            return rows
    except QueryCanceled as error:
        raise RankingCut from error


def nearest(conn, vector, params, depth, *, exact=False):
    """(opening ID, text digest, cosine distance) for the eligible openings whose texts are among the `depth` texts
    nearest the query vector, nearest first. `exact` sorts every eligible text instead of scanning the graph."""
    rows = bounded(conn, nearest_query(len(vector), exact=exact),
                   params | {"vector": vector_text(vector), "depth": depth})
    return sorted(((row["id"], row["text_digest"], row["distance"]) for row in rows), key=lambda row: (row[2], row[0]))


def ranked(conn, vectors, params, depth):
    """Yield (opening ID, score) best first, where the score is 1 minus the opening's least distance to any query
    vector, ties by ID: the order of sorting the whole pool.

    The `depth` best openings are among each vector's `depth` nearest texts, so a pass settles that many places
    exactly, and only a check that still needs candidates reads a deeper pass. A pass that ends short of its
    depth for every vector has read the whole embedded pool."""
    if not vectors:
        return
    yielded, texts = set(), None
    while True:
        best, exhausted = {}, True
        for vector in vectors:
            rows = nearest(conn, vector, params, depth)
            found = len({digest for _, digest, _ in rows})
            if found < depth:
                # A scan that hit pgvector's memory budget returns what it found, short like an exhausted pool. Only
                # a pass holding every embedded text is one; any other is redone exactly.
                if texts is None:
                    texts = bounded(conn, sql.SQL(EMBEDDED_TEXTS).format(model=sql.Literal(embedding_model()),
                                                                         eligible=ELIGIBLE), params)[0]["n"]
                if found < texts:
                    rows = nearest(conn, vector, params, depth, exact=True)
                    found = len({digest for _, digest, _ in rows})
            exhausted &= found < depth
            for opening, _, distance in rows:
                best[opening] = min(best.get(opening, distance), distance)
        order = sorted(best.items(), key=lambda item: (item[1], item[0]))
        for opening, distance in order if exhausted else order[:depth]:
            if opening not in yielded:
                yielded.add(opening)
                yield opening, 1 - distance
        if exhausted:
            return
        depth *= DEEPEN


def boosted(conn, vectors, params, depth):
    """Yield (opening ID, score) best first, where a confirmed opening's score gains CONFIRMED_BOOST. Both orders are
    best first, so merging them settles each place as soon as both have passed it."""
    if not vectors:
        return
    query = sql.SQL(CONFIRMED_SCORES).format(confirmed=CONFIRMED, model=sql.Literal(embedding_model()),
                                             dims=sql.Literal(len(vectors[0])))
    rows = bounded(conn, query, params | {"vectors": [vector_text(vector) for vector in vectors]})
    confirmed = ((-(row["score"] + CONFIRMED_BOOST), row["id"]) for row in rows)
    everyone = ((-score, opening) for opening, score in ranked(conn, vectors, params, depth))
    yielded = set()
    for score, opening in heapq.merge(confirmed, everyone):
        if opening not in yielded:
            yielded.add(opening)
            yield opening, -score


def _pool_params(conn, settings, *, excluded=()):
    lists, = bounded(conn, KEY_LISTS, {"search_keys": search_keys(settings), "revision": location_keys_revision()})
    # Pass the scan horizon as a value so PostgreSQL can estimate how few reads a recent scan missed.
    scan = bounded(conn, "SELECT snapshot_xmin FROM rolewatch_index.location_keys_scan", {})
    stale = bounded(conn, index_store.STALE_KEY_OPENINGS, {
        "steps": list(fact_steps()), "current_lists": lists["current_lists"], "horizon": scan[0]["snapshot_xmin"],
    }) if scan else []
    return {"model": embedding_model(), "excluded": list(excluded), "excluded_lists": lists["excluded_lists"],
            "confirmed_lists": lists["confirmed_lists"], "stale": [row["opening_id"] for row in stale]}


def ordered_candidates(conn, vectors, settings, limit, excluded=()):
    for name, value in ANN_SEARCH.items():
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))
    params = _pool_params(conn, settings, excluded=excluded)
    yield from boosted(conn, vectors, params, FIRST_DEPTH * limit)
    # Embedding backlogs must not hide verified openings.
    for row in bounded(conn, UNEMBEDDED, params):
        yield row["id"], None


def ann_index_name(model):
    return f"embeddings_ann_{sha256(model.encode()).hexdigest()[:12]}"


# Indexes on the index's big tables: the HNSW index on the current model's embeddings ranking reads, the lookups
# from an embedded text and from a read text to the versions that carry them, and dedup's lookups by employer, role
# and places. Each builds CONCURRENTLY outside the migrations, since a build over millions of rows can outlast their
# statement timeout and a plain build would block the crawl's writes.
def search_indexes(dimensions=EMBEDDING_DIMENSIONS):
    model = embedding_model()
    return {
        ann_index_name(model): sql.SQL(
            "CREATE INDEX CONCURRENTLY {name} ON rolewatch_index.embeddings "
            "USING hnsw ((embedding::halfvec({dims})) halfvec_cosine_ops) WHERE model = {model}"
        ).format(name=sql.Identifier(ann_index_name(model)), dims=sql.Literal(dimensions), model=sql.Literal(model)),
        "posting_versions_embedding_key": sql.SQL(
            "CREATE INDEX CONCURRENTLY posting_versions_embedding_key ON rolewatch_index.posting_versions (embedding_key)"),
        "openings_role": sql.SQL("CREATE INDEX CONCURRENTLY openings_role ON rolewatch_index.openings "
                                 "(employer_key, role_key, id) WHERE state<>'merged'"),
        # Keyed on each side's first place, not the whole lists: one posting can name hundreds of stores, more than
        # an index row holds. dedup_pairs compares the full lists on the rows it finds.
        "openings_role_first_places": sql.SQL(
            "CREATE INDEX CONCURRENTLY openings_role_first_places ON rolewatch_index.openings "
            "(employer_key, role_key, (COALESCE(city_keys[1], '')), (COALESCE(country_keys[1], '')), id) "
            "WHERE state<>'merged'"),
        # The merges into an opening, which the recheck of past merges looks up for each survivor.
        "opening_merges_into": sql.SQL("CREATE INDEX CONCURRENTLY opening_merges_into ON rolewatch_index.opening_merges "
                                       "(into_id)"),
        "openings_unsigned": sql.SQL("CREATE INDEX CONCURRENTLY openings_unsigned ON rolewatch_index.openings (id) "
                                     "WHERE signed_version IS DISTINCT FROM current_version AND state<>'merged'"),
        # Retention keeps a saved read while any kept posting has its text (index_retention).
        "board_location_digest": sql.SQL(
            "CREATE INDEX CONCURRENTLY board_location_digest ON rolewatch_index.version_board_facts (location_digest)"),
        "posting_versions_read_digest": sql.SQL(
            "CREATE INDEX CONCURRENTLY posting_versions_read_digest ON rolewatch_index.posting_versions (read_digest)"),
    }


# Search indexes a later definition replaced. openings_role_places held whole place lists, and a posting naming
# hundreds of stores made its row too big to save, which failed every dedup signing pass.
RETIRED_SEARCH_INDEXES = ("openings_role_places",)


def ensure_search_indexes(dimensions=EMBEDDING_DIMENSIONS):
    """Drop retired search indexes, then build each missing one, replacing one an interrupted build left invalid.
    Returns the names built. One process builds at a time; another finds the lock held and leaves the build to it."""
    built = []
    with connect(current_conninfo(), autocommit=True) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(hashtext('index_match.search_indexes'))").fetchone()[0]:
            return built
        # A serial build keeps the graph in this session's memory: parallel builds need the host's small /dev/shm.
        conn.execute("SET statement_timeout = 0")
        conn.execute("SET maintenance_work_mem = '2GB'")
        conn.execute("SET max_parallel_maintenance_workers = 0")
        for name in RETIRED_SEARCH_INDEXES:
            conn.execute(sql.SQL("DROP INDEX CONCURRENTLY IF EXISTS rolewatch_index.{}").format(sql.Identifier(name)))
        for name, create in search_indexes(dimensions).items():
            row = conn.execute("""SELECT i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid
                                  WHERE c.relname = %s AND c.relnamespace = 'rolewatch_index'::regnamespace""",
                               (name,)).fetchone()
            if row is not None and row[0]:
                continue
            if row is not None:
                conn.execute(sql.SQL("DROP INDEX CONCURRENTLY rolewatch_index.{}").format(sql.Identifier(name)))
            started = monotonic()
            event("index_search_index_building", index=name)
            conn.execute(create)
            event("index_search_index_built", index=name, seconds=round(monotonic() - started))
            built.append(name)
    return built


def index_facts(board, location, detail):
    """The facts the check reads: board claims stay provisional until the description group that can contradict
    them has run."""
    if location is not None and location.work_options.unread_cause:
        location = None
    unread = {field: Fact(unread_cause="deferred")
              for step, facts in ((description_facts.LOCATION_STEP, location), (description_facts.STEP, detail))
              if facts is None for field in description_facts.STEP_FIELDS[step]}
    if unread:
        board = board.model_copy(update=unread)
    return merge(with_location_read(board, location), *(facts for facts in (location, detail) if facts is not None))


def location_key_rows(conn, opening_ids):
    """(opening ID, version, reads saved, keys, confirmed keys) for the openings' current
    versions, from the same facts the check on ranked pages reads."""
    location, detail = fact_steps()
    return [(row["id"], row["version"], row["saved"],
             *location_keys(facts))
            for page in batched(opening_ids, MATCH_PAGE)
            for row, board, saved in index_store.match_facts(conn, page, (location, detail))
            if row["batchable"]
            for facts in (index_facts(board, saved.get(location), saved.get(detail)),)]


def fact_steps():
    steps = digests([description_facts.LOCATION_STEP, description_facts.STEP])
    return steps[description_facts.LOCATION_STEP], steps[description_facts.STEP]


def checked_openings(conn, openings, settings, steps, *, limit=None, detail_candidates=None):
    """Check pages in order, stopping once enough openings pass when a cut is set."""
    location, detail = steps
    # Check the first ranking pass before asking for more. Grow with the number checked so a
    # selective preview reaches full pages without paying for a deep search up front.
    order = iter(openings)
    page_size = min(MATCH_PAGE, FIRST_DEPTH * limit) if limit is not None else MATCH_PAGE
    checked = 0
    while page := tuple(islice(order, page_size)):
        checked += len(page)
        page_size = min(MATCH_PAGE, checked)
        for row, board, saved in index_store.match_facts(conn, page, steps):
            result = check(index_facts(board, saved.get(location), saved.get(detail)), settings)
            ref = row["id"], row["version"]
            if (row["batchable"] and detail_candidates is not None and result.outcome == "continue" and detail not in saved
                    and description_facts.open_remote_hiring_area(board, saved.get(location))):
                detail_candidates.add(ref)
            yield ref, result
            if limit is not None and result.outcome == "continue":
                limit -= 1
                if limit == 0:
                    return


def match(workspace, brief, settings, *, limit=None, rank_seconds=None, queue_fact_reads=True, focus_slots=None):
    """Return the ranked postings that pass eligibility in one read snapshot, then those of the companies the
    workspace covers that rank below the cut or have no rank yet."""
    limit = MATCH_CANDIDATES if limit is None else limit
    rank_seconds = MATCH_SECONDS if rank_seconds is None else rank_seconds
    if limit <= 0:
        return []
    excluded = []
    if workspace is not None:
        with bind_workspace(workspace), db() as conn:
            excluded = index_store.decided_openings(conn)
    title_count = len(brief.get("titles", [])) if focus_slots and brief.get("skills") else 0
    vectors = query_vectors(brief, include_titles=True) if title_count else query_vectors(brief)
    focused = vectors[title_count:] if title_count else []
    if focused:
        vectors = vectors[:title_count]
    steps = fact_steps()
    detail_candidates = set() if queue_fact_reads else None
    with db(control=True, read_snapshot=True) as conn:
        cut = []

        def until_cut(order):
            # Ending the order, rather than raising through the page checks, still checks the page it was filling.
            try:
                for opening, _ in order:
                    yield opening
            except RankingCut:
                cut.append(True)

        def collect(vectors, count, excluded_ids):
            return [ref for ref, result in checked_openings(
                conn, until_cut(ordered_candidates(conn, vectors, settings, count, excluded_ids)), settings, steps,
                limit=count, detail_candidates=detail_candidates) if result.outcome == "continue"]

        deadline = monotonic() + rank_seconds
        focus_seconds = min(6, rank_seconds / 3) if focused else 0
        token = _deadline.set(deadline - focus_seconds)
        try:
            candidates = collect(vectors, limit, excluded)
        finally:
            _deadline.reset(token)
        if focused:
            # The title list still leads. Reserve part of the shortlist for work found by title and focus.
            title_slots, count = focus_slots
            first = candidates[:title_slots]
            token = _deadline.set(min(deadline, monotonic() + focus_seconds))
            try:
                extra = collect(focused, count, [*excluded, *(ref[0] for ref in first)])
            finally:
                _deadline.reset(token)
            candidates = list(dict.fromkeys([*first, *extra, *candidates[title_slots:]]))[:limit]
        if cut:
            # Screen what was found rather than hold the snapshot. The next search ranks again.
            event("index_match_cut", level="warn", workspace_id=workspace and str(workspace), seconds=rank_seconds,
                  candidates=len(candidates), limit=limit)
        found = {opening for opening, _ in candidates}
        if workspace is not None:
            covered = index_store.covered_openings(conn, workspace, [*excluded, *found])
            candidates += [ref for ref, result in checked_openings(
                conn, covered, settings, steps, limit=limit, detail_candidates=detail_candidates)
                if result.outcome == "continue"]
        postings = [row | {"ranked": row["id"] in found} for row in index_store.match_postings(conn, candidates)]
    if detail_candidates is not None:
        # A ranked remote posting with no stated hiring area may name applicant requirements that place it.
        detail_due = [ref for row in postings if (ref := (row["id"], row["version"])) in detail_candidates
                      and description_facts.needs_detail_read(row["posting"]["description"])]
        if detail_due:
            with db(control=True) as conn:
                index_store.demand_detail_reads(conn, detail_due)
    return postings
