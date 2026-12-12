"""Embed posting versions and rank open index openings against a Search Brief."""
import heapq
import os
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from functools import cache
from hashlib import sha256
from itertools import batched, islice
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import monotonic

from openai import OpenAIError
from psycopg import sql

from . import description_facts, index_store, index_version
from .ai_steps import digests
from .config import INDEX_WORKSPACE_ID
from .criteria import stage_brief
from .eligibility import check, confirmed_keys, location_keys, search_keys
from .index_version import BOARD_FACTS_REVISION, embedding_input, posting_text as opening_text
from .posting_facts import Fact, merge
from .paid_usage import PaidUsageLimit, bind_provider_claim_check, daily_budget, invoke_embedding
from .store import bind_workspace, connect, current_conninfo, db
from .telemetry import event, failure_reason

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 512
EMBEDDING_BATCH = 128
# Pages embedded at once. One request at a time embedded about 1,000 openings a minute.
EMBEDDING_CONCURRENCY = 8
# UTF-8 byte limits bound tokens for a single input and a provider request.
EMBEDDING_REQUEST_BYTES = 280_000
BRIEF_TEXT = "{title}\n{skills}"
RANKING_ENGINE = "dense_per_title"
ENGINES = ("dense", "dense_per_title", "fused")
RRF_K = 60
EMBEDDING_STEP = "index_embedding"
# The daily_budgets name INDEX_EMBEDDING_DAILY_USD bounds.
EMBEDDING_BUDGET = "index_embedding"
QUERY_STEP = "index_match"
MATCH_PAGE = 250
# 2,000 kept about 166 of 193 strong positives on the 2026-12-11 recall check, against 159 at 1,000 (owner's choice).
MATCH_CANDIDATES = 2000
RANK_DEPTHS = (300, 600, 1000, 2000, 5000)
MATCH_P95_SECONDS = 10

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
CURRENT_KEYS = """(k.opening_id, k.version) = (p.id, p.version) AND k.revision = %(keys_revision)s
      AND k.opening_id <> ALL(%(stale)s::bigint[])"""
# A posting is kept unless its current keys, computed from the facts the check reads, leave out the search's keys.
# A posting with no current keys is always kept.
KEPT_BY_LOCATION = f"""NOT EXISTS (
    SELECT FROM rolewatch_index.location_keys k
    WHERE {CURRENT_KEYS} AND NOT (k.keys && %(search_keys)s::text[])
)"""
# A posting is confirmed when its current confirmed keys (eligibility.confirmed_keys) hold one of the search's keys.
# A confirmed posting is always a kept one.
CONFIRMED_BY_LOCATION = f"""EXISTS (
    SELECT FROM rolewatch_index.location_keys k
    WHERE {CURRENT_KEYS} AND k.confirmed && %(search_keys)s::text[]
)"""

RANK_POOL = sql.SQL("""
    SELECT p.id, p.posting->>'title' AS title, p.posting->>'description' AS description, e.embedding
    FROM ({postings}) p
    LEFT JOIN rolewatch_index.embeddings e ON e.text_digest = p.embedding_key AND e.model = %(model)s
    WHERE (%(ids)s::bigint[] IS NULL OR p.id = ANY(%(ids)s)) AND p.id NOT IN (SELECT unnest(%(excluded)s::bigint[]))
      AND {kept}
""").format(postings=sql.SQL(OPEN_POSTINGS), kept=sql.SQL(KEPT_BY_LOCATION))

# The open current versions a search may rank, or only the confirmed ones: the same pool as RANK_POOL, without
# reading posting text.
POOL = """
    SELECT p.id, p.embedding_key FROM ({postings}) p
    WHERE (%(ids)s::bigint[] IS NULL OR p.id = ANY(%(ids)s)) AND p.id <> ALL(%(excluded)s::bigint[]) AND {location}
"""
ELIGIBLE = sql.SQL(POOL).format(postings=sql.SQL(OPEN_POSTINGS), location=sql.SQL(KEPT_BY_LOCATION))
CONFIRMED = sql.SQL(POOL).format(postings=sql.SQL(OPEN_POSTINGS), location=sql.SQL(CONFIRMED_BY_LOCATION))

# One query vector's nearest embedded texts among the eligible openings, read in distance order from the HNSW index
# (ann_index()) and kept only while an eligible opening carries the text. The index reads the cast to the
# embedding's dimensions; without it, the same query sorts every embedding exactly.
NEAREST = """
    WITH nearest AS MATERIALIZED (
        SELECT e.text_digest, e.embedding::halfvec({dims}) <=> %(vector)s::halfvec({dims}) AS distance
        FROM rolewatch_index.embeddings e
        WHERE e.model = {model} AND EXISTS (SELECT FROM ({eligible}) p WHERE p.embedding_key = e.text_digest)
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
ANN_SEARCH = {"hnsw.ef_search": "400", "hnsw.iterative_scan": "strict_order", "hnsw.max_scan_tuples": "2000000000",
              "hnsw.scan_mem_multiplier": "4", "work_mem": "64MB"}

def embedding_model():
    return f"{EMBEDDING_MODEL}:{EMBEDDING_DIMENSIONS}:{index_version.EMBEDDING_TEXT_CHARS}"


def query_vectors(brief, engine):
    brief = stage_brief(brief, "index_match")
    titles, skills = brief.get("titles", []), "\n".join(brief.get("skills", []))
    targets = titles if engine == "dense_per_title" and titles else ["\n".join(titles)]
    texts = [BRIEF_TEXT.format(title=title, skills=skills).strip() for title in targets]
    return embed(texts, step=QUERY_STEP)[0] if any(texts) else []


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


def _versions_to_embed(conn, after, model):
    """The next window of open openings after `after`, with the current versions among them that lack an embedding.

    The window comes from the primary key first, so each page reads a few rows and never joins the whole index."""
    ids = [row["id"] for row in conn.execute("""
        SELECT id FROM rolewatch_index.openings WHERE state='open' AND id > %s ORDER BY id LIMIT %s
    """, (after, EMBEDDING_BATCH))]
    if not ids:
        return [], None
    return conn.execute("""
        SELECT o.id,v.embedding_key,v.posting
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        WHERE o.id = ANY(%(ids)s) AND NOT EXISTS (
            SELECT FROM rolewatch_index.embeddings e WHERE e.text_digest=v.embedding_key AND e.model=%(model)s
        )
        ORDER BY o.id
    """, {"ids": ids, "model": model}).fetchall(), ids[-1]


def embed_openings(check_cancelled):
    """Fill missing current embeddings for open postings, saving each request before advancing."""
    try:
        dollars = Decimal(os.getenv("INDEX_EMBEDDING_DAILY_USD", "1.00"))
        if not dollars.is_finite() or dollars < 0:
            raise InvalidOperation
    except InvalidOperation:
        event("index_embedding_failed", level="warn", reason="invalid_daily_budget")
        return 0
    if not dollars:
        return 0

    after, total, error = 0, 0, None
    model = embedding_model()
    pending = set()
    with (bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(None), daily_budget(EMBEDDING_BUDGET, dollars),
          ThreadPoolExecutor(max_workers=EMBEDDING_CONCURRENCY) as pool):
        while error is None:
            check_cancelled()
            with db(control=True) as conn:
                page, last = _versions_to_embed(conn, after, model)
            if last is None:
                break
            after = last
            if page:
                pending.add(pool.submit(copy_context().run, _embed_page, page, model, check_cancelled))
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


def _embed_page(page, model, check_cancelled):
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
    return offset, None


def _settle_pages(done, total, error):
    """Add the pages that finished. The first budget or provider error stops the pass, as it always has."""
    for future in done:
        saved, stopped_by = future.result()
        total += saved
        error = error or stopped_by
    return total, error


def rank_legs(engine, limit, dense, lexical):
    if engine != "fused":
        return dense(limit)

    scores = defaultdict(float)
    # RRF ranks are over the whole pool, so a request for a smaller page keeps the same ordering.
    for ids in ([opening_id for opening_id, _ in dense(None)], lexical()):
        for position, opening_id in enumerate(ids, 1):
            scores[opening_id] += 1 / (RRF_K + position)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:limit]


def rank_pool(conn, pool, params, brief, engine, limit, vectors):
    def dense(depth):
        if not vectors:
            return []
        distances = sql.SQL(", ").join(sql.SQL("embedding <=> {}::halfvec").format(sql.Placeholder(f"v{i}"))
                                       for i in range(len(vectors)))
        rows = conn.execute(sql.SQL("""
            SELECT id, 1 - least({distances}) AS score
            FROM ({pool}) p WHERE embedding IS NOT NULL
            ORDER BY score DESC, id LIMIT %(depth)s
        """).format(distances=distances, pool=pool),
            params | {"depth": depth} | {f"v{i}": vector_text(v) for i, v in enumerate(vectors)})
        return [(row["id"], row["score"]) for row in rows]

    def lexical():
        terms = " ".join([*brief.get("titles", []), *brief.get("skills", [])])
        rows = conn.execute(sql.SQL("""
            WITH terms AS (
                SELECT to_tsquery('simple', string_agg(quote_literal(term), ' | ')) AS query
                FROM unnest(tsvector_to_array(to_tsvector('simple', %(terms)s))) term
            ), documents AS (
                SELECT id, to_tsvector('simple', title || ' ' ||
                    left(coalesce(description, ''), %(chars)s)) AS document
                FROM ({pool}) p
            )
            SELECT id FROM documents, terms
            WHERE document @@ query
            ORDER BY ts_rank_cd(document, query) DESC, id
        """).format(pool=pool), params | {"terms": terms})
        return [row["id"] for row in rows]

    return rank_legs(engine, limit, dense, lexical)


def nearest(conn, vector, params, depth, *, exact=False):
    """(opening ID, text digest, cosine distance) for the eligible openings whose texts are among the `depth` texts
    nearest the query vector, nearest first. `exact` sorts every eligible text instead of scanning the graph."""
    query = sql.SQL(NEAREST).format(dims=sql.Literal(len(vector)), model=sql.Literal(embedding_model()),
                                    eligible=ELIGIBLE, exact=sql.SQL("+ 0" if exact else ""))
    rows = conn.execute(query, params | {"vector": vector_text(vector), "depth": depth})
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
                    texts = conn.execute(sql.SQL(EMBEDDED_TEXTS).format(model=sql.Literal(embedding_model()),
                                                                        eligible=ELIGIBLE), params).fetchone()["n"]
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
    rows = conn.execute(query, params | {"vectors": [vector_text(vector) for vector in vectors]})
    confirmed = ((-(row["score"] + CONFIRMED_BOOST), row["id"]) for row in rows)
    everyone = ((-score, opening) for opening, score in ranked(conn, vectors, params, depth))
    yielded = set()
    for score, opening in heapq.merge(confirmed, everyone):
        if opening not in yielded:
            yielded.add(opening)
            yield opening, -score


def search_settings(conn):
    """Bound the transaction's HNSW scans by the depth asked, not by pgvector's defaults."""
    for name, value in ANN_SEARCH.items():
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))


def _pool_params(conn, settings, *, opening_ids=None, excluded=()):
    revision = location_keys_revision()
    return {"model": embedding_model(), "ids": opening_ids, "chars": index_version.EMBEDDING_TEXT_CHARS,
            "excluded": list(excluded), "keys_revision": revision,
            "search_keys": search_keys(settings), "stale": index_store.stale_key_openings(conn, fact_steps(), revision)}


def rank(conn, brief, vectors, settings, limit=None, *, opening_ids=None, excluded=()):
    """Return (opening ID, score) pairs from the open index in the caller's snapshot, leaving out the openings
    whose location keys rule out the search."""
    search_settings(conn)
    params = _pool_params(conn, settings, opening_ids=opening_ids, excluded=excluded)
    return list(islice(boosted(conn, vectors, params, FIRST_DEPTH * (limit or MATCH_CANDIDATES)), limit))


def unranked(conn, settings, ranked_or_excluded):
    """Open openings without an embedding yet, which the location keys keep, so an embedding backlog hides none."""
    rows = conn.execute(sql.SQL("SELECT id FROM ({pool}) p WHERE embedding IS NULL ORDER BY id").format(pool=RANK_POOL),
                        _pool_params(conn, settings, excluded=ranked_or_excluded))
    return [row["id"] for row in rows]


def pool_order(conn, settings, vectors, excluded, depth, counts):
    """Yield the pool's openings in match order: ranked best first, then, only once ranking has read the whole
    embedded pool, the openings without an embedding. `counts["embedded"]` holds how many were ranked."""
    params = _pool_params(conn, settings, excluded=excluded)
    counts["embedded"] = 0
    for opening, _ in boosted(conn, vectors, params, depth):
        counts["embedded"] += 1
        yield opening
    # Ranking reads only embedded openings, so none of them can be unranked.
    yield from unranked(conn, settings, excluded)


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
        "openings_unsigned": sql.SQL("CREATE INDEX CONCURRENTLY openings_unsigned ON rolewatch_index.openings (id) "
                                     "WHERE signed_version IS DISTINCT FROM current_version AND state<>'merged'"),
        # Retention keeps a saved read while any kept posting has its text (index_retention).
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


def index_facts(board, saved, location, detail):
    """The facts the check reads: board claims stay provisional until the description group that can contradict
    them has run."""
    unread = {field: Fact(unread_cause="deferred")
              for step, digest in ((description_facts.LOCATION_STEP, location), (description_facts.STEP, detail))
              if digest not in saved for field in description_facts.STEP_FIELDS[step]}
    if unread:
        board = board.model_copy(update=unread)
    return merge(board, *(saved[step] for step in (location, detail) if step in saved))


def location_key_rows(conn, opening_ids):
    """(opening ID, version, read digests, reads saved, keys, confirmed keys) for the openings' current
    versions, from the same facts the check on ranked pages reads."""
    location, detail = fact_steps()
    return [(row["id"], row["version"], row["read_digests"], row["saved"],
             location_keys(facts), confirmed_keys(facts))
            for page in batched(opening_ids, MATCH_PAGE)
            for row, board, saved in index_store.match_facts(conn, page, (location, detail))
            for facts in (index_facts(board, saved, location, detail),)]


def _check_posting(board, saved, location, detail, settings):
    return check(index_facts(board, saved, location, detail), settings)


def fact_steps():
    steps = digests([description_facts.LOCATION_STEP, description_facts.STEP])
    return steps[description_facts.LOCATION_STEP], steps[description_facts.STEP]


def _label_checks(conn, openings, settings, location, detail):
    """The check's drops among the open labeled openings, and the open ones it keeps."""
    drops, kept = {}, set()
    for page in batched(sorted(openings), MATCH_PAGE):
        for row, board, saved in index_store.match_facts(conn, page, (location, detail)):
            result = _check_posting(board, saved, location, detail, settings)
            if result.outcome == "excluded":
                drops[str(row["id"])] = result.model_dump(mode="json", include={"criterion", "evidence"})
            else:
                kept.add(row["id"])
    return drops, kept


def check_labels(openings, settings):
    """Audit known postings even when replay data cannot support ranking."""
    with db(control=True, read_snapshot=True) as conn:
        return _label_checks(conn, openings, settings, *fact_steps())[0]


def match(workspace, brief, settings, *, evidence=None, limit=None, watched=None):
    """Fill the cut from the ranked index. An audit includes jobs with saved decisions. A guest has no workspace, so
    nothing is left out for a decision."""
    limit = MATCH_CANDIDATES if limit is None else limit
    if limit <= 0:
        return []
    audit = watched is not None
    excluded = []
    if not audit and workspace is not None:
        with bind_workspace(workspace), db() as conn:
            excluded = index_store.decided_openings(conn)
    vectors = query_vectors(brief, RANKING_ENGINE)
    location, detail = fact_steps()
    candidates, versions, rejected, unread, detail_candidates = [], {}, {}, [], {}
    with db(control=True, read_snapshot=True) as conn:
        search_settings(conn)
        # Ranking reads only as deep as the check needs. An embedding backlog must not hide verified openings.
        counts, ranked = {"embedded": 0}, []
        order = pool_order(conn, settings, vectors, excluded, FIRST_DEPTH * limit, counts)
        pending = set(watched) if audit else set()
        checked = 0
        for page in batched(order, MATCH_PAGE):
            ranked.extend(page)
            for row, board, saved in index_store.match_facts(conn, page, (location, detail)):
                checked += 1
                opening = row["id"]
                result = _check_posting(board, saved, location, detail, settings)
                pending.discard(opening)
                if location not in saved:
                    unread.append((opening, row["version"]))
                if result.outcome == "continue":
                    candidates.append(opening)
                    if not audit:
                        ref = opening, row["version"]
                        versions[opening] = ref[1]
                        location_facts = saved.get(location)
                        if (detail not in saved and (location_facts is None or not location_facts.work_options.claims)
                                and description_facts.open_remote_hiring_area(board)):
                            detail_candidates[ref] = board
                    if len(candidates) == limit:
                        break
                elif audit and (opening in watched or checked <= max(RANK_DEPTHS)):
                    rejected[str(opening)] = result.model_dump(mode="json", include={"criterion", "evidence"})
            if len(candidates) == limit:
                break
        if audit:
            # Audit every labeled opening, including those the check never reached and those the location keys
            # left out of the pool, so each open label counts toward recall.
            drops, kept = _label_checks(conn, pending, settings, location, detail)
            rejected.update(drops)
            evidence.update(eligible_openings=candidates, ranked_openings=ranked[:max(RANK_DEPTHS)],
                            ranked_labels=sorted(watched.intersection(ranked)),
                            unpooled_labels=sorted(kept.difference(ranked)),
                            pool_size=len(ranked), embedded_pool=counts["embedded"], ranked=True, check_drops=rejected)
        elif evidence is not None:
            evidence["postings"] = index_store.match_postings(conn, list(versions.items()))
        postings = detail_candidates and index_store.postings_for_facts(conn, detail_candidates, active=True)
        detail_due = [ref for ref, posting in postings.items()
                      if description_facts.location_silent(posting) and
                      description_facts.needs_detail_read(detail_candidates[ref], posting["description"])]
    if (unread or detail_due) and not audit:
        # The location reads take what searches rank first, so the next match can tell these openings apart.
        with db(control=True) as conn:
            index_store.demand_reads(conn, unread, detail=detail_due)
    return candidates
