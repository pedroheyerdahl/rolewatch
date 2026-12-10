"""Embed posting versions and rank open index openings against a Search Brief."""
import os
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from functools import cache
from hashlib import sha256
from itertools import batched
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import sleep

from openai import OpenAIError, RateLimitError
from psycopg import sql

from . import description_facts, index_store, index_version
from .ai_steps import digests
from .config import INDEX_WORKSPACE_ID
from .criteria import stage_brief
from .eligibility import check, location_keys, search_keys
from .index_version import BOARD_FACTS_REVISION, embedding_input, posting_text as opening_text
from .posting_facts import Fact, merge
from .paid_usage import PaidUsageLimit, bind_provider_claim_check, daily_budget, invoke_embedding
from .store import bind_workspace, db
from .telemetry import event, failure_reason

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 512
EMBEDDING_BATCH = 128
# Pages embedded at once. One request at a time embedded about 1,000 openings a minute.
EMBEDDING_CONCURRENCY = 8
EMBEDDING_ATTEMPTS = 4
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
MATCH_CANDIDATES = 1000
RANK_DEPTHS = (300, 600, 1000, 2000, 5000)
SHADOW_CUTS = RANK_DEPTHS[2:]
MATCH_P95_SECONDS = 10

OPEN_POSTINGS = """
    SELECT o.id, v.version, v.posting, v.embedding_key, v.board_facts_revision
    FROM rolewatch_index.openings o
    JOIN rolewatch_index.posting_versions v
        ON (v.opening_id, v.version) = (o.id, o.current_version)
    WHERE o.state = 'open'
"""

# Keys follow the rules and the facts they read: the board reader, the location read and the detail read. A change
# to any of them recomputes every key.
KEYS_CODE_REVISION = sha256("\n".join([
    BOARD_FACTS_REVISION, *(sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
                            for name in ("eligibility.py", "posting_facts.py", "countries.json", "utc_offsets.json")),
]).encode()).hexdigest()


@cache
def location_keys_revision():
    return sha256("\n".join([KEYS_CODE_REVISION, *fact_steps()]).encode()).hexdigest()


# A posting is kept unless its saved keys, computed from the facts the check reads, leave out the search's keys.
# Keys count only while they match what the check sees in the same snapshot: the rules, the board read, and every
# saved location and detail read of the posting's text. The last scan saw every read saved by a transaction older
# than its snapshot horizon, so the openings with a read saved since then (`stale`), even one that scan could not
# see yet, keep no keys until the next scan. A posting with no current keys is always kept.
KEPT_BY_LOCATION = """NOT EXISTS (
    SELECT FROM rolewatch_index.location_keys k
    WHERE (k.opening_id, k.version) = (p.id, p.version) AND k.revision = %(keys_revision)s
      AND k.board_read = (p.board_facts_revision IS NOT DISTINCT FROM %(board_revision)s)
      AND NOT (k.keys && %(search_keys)s::text[]) AND k.opening_id <> ALL(%(stale)s::bigint[])
)"""

RANK_POOL = sql.SQL("""
    SELECT p.id, p.posting->>'title' AS title, p.posting->>'description' AS description, e.embedding
    FROM ({postings}) p
    LEFT JOIN rolewatch_index.embeddings e ON e.text_digest = p.embedding_key AND e.model = %(model)s
    WHERE (%(ids)s::bigint[] IS NULL OR p.id = ANY(%(ids)s)) AND p.id NOT IN (SELECT unnest(%(excluded)s::bigint[]))
      AND {kept}
""").format(postings=sql.SQL(OPEN_POSTINGS), kept=sql.SQL(KEPT_BY_LOCATION))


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
        for attempt in range(EMBEDDING_ATTEMPTS):
            try:
                vectors, _ = invoke_embedding(EMBEDDING_MODEL, batch, dimensions=EMBEDDING_DIMENSIONS,
                                              step=EMBEDDING_STEP)
                break
            except RateLimitError as exc:
                # Several requests at once can brush the provider's rate limit. A failed attempt costs nothing.
                if attempt == EMBEDDING_ATTEMPTS - 1:
                    return offset, exc
                sleep(2 ** attempt)
            except (PaidUsageLimit, OpenAIError) as exc:
                return offset, exc
        check_cancelled()
        end = offset + len(batch)
        with db(control=True) as conn, conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO rolewatch_index.embeddings (text_digest, model, embedding)
                VALUES (%s, %s, %s::halfvec)
                ON CONFLICT DO NOTHING
            """, [(key, model, vector_text(vector)) for key, vector in zip(keys[offset:end], vectors, strict=True)])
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


def _pool_params(conn, settings, *, opening_ids=None, excluded=()):
    return {"model": embedding_model(), "ids": opening_ids, "chars": index_version.EMBEDDING_TEXT_CHARS,
            "excluded": list(excluded), "keys_revision": location_keys_revision(), "board_revision": BOARD_FACTS_REVISION,
            "search_keys": search_keys(settings), "stale": index_store.stale_key_openings(conn, fact_steps())}


def rank(conn, brief, vectors, settings, limit=None, *, opening_ids=None, excluded=()):
    """Return (opening ID, score) pairs from the open index in the caller's snapshot, leaving out the openings
    whose location keys rule out the search."""
    params = _pool_params(conn, settings, opening_ids=opening_ids, excluded=excluded)
    return rank_pool(conn, RANK_POOL, params, brief, RANKING_ENGINE, limit, vectors)


def unranked(conn, settings, ranked_or_excluded):
    """Open openings without an embedding yet, which the location keys keep, so an embedding backlog hides none."""
    rows = conn.execute(sql.SQL("SELECT id FROM ({pool}) p WHERE embedding IS NULL ORDER BY id").format(pool=RANK_POOL),
                        _pool_params(conn, settings, excluded=ranked_or_excluded))
    return [row["id"] for row in rows]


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
    """(opening ID, version, board read, read digests, reads saved, keys) for the openings' current versions, from
    the same facts the check on ranked pages reads."""
    location, detail = fact_steps()
    return [(row["id"], row["version"], row["board_facts"] is not None, row["read_digests"], row["saved"],
             location_keys(index_facts(board, saved, location, detail)))
            for page in batched(opening_ids, MATCH_PAGE)
            for row, board, saved in index_store.match_facts(conn, page, (location, detail))]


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
    """Fill the cut from the ranked index. An audit includes jobs with saved decisions."""
    limit = MATCH_CANDIDATES if limit is None else limit
    if limit <= 0:
        return []
    audit = watched is not None
    excluded = []
    if not audit:
        with bind_workspace(workspace), db() as conn:
            excluded = index_store.decided_openings(conn)
    vectors = query_vectors(brief, RANKING_ENGINE)
    location, detail = fact_steps()
    candidates, versions, rejected = [], {}, {}
    with db(control=True, read_snapshot=True) as conn:
        ranked = [opening for opening, _ in rank(conn, brief, vectors, settings, excluded=excluded)]
        # An embedding backlog must not hide verified openings.
        embedded = len(ranked)
        ranked.extend(unranked(conn, settings, [*excluded, *ranked]))
        pending = set(watched) if audit else set()
        checked = 0
        for page in batched(ranked, MATCH_PAGE):
            for row, board, saved in index_store.match_facts(conn, page, (location, detail)):
                checked += 1
                opening = row["id"]
                result = _check_posting(board, saved, location, detail, settings)
                pending.discard(opening)
                if result.outcome == "continue":
                    candidates.append(opening)
                    if not audit:
                        versions[opening] = row["version"]
                    if len(candidates) == limit:
                        break
                elif audit and (opening in watched or checked <= max(RANK_DEPTHS)):
                    rejected[str(opening)] = result.model_dump(mode="json", include={"criterion", "evidence"})
            if len(candidates) == limit:
                break
        if audit:
            # Audit every labeled opening, including those ranked below the last cut and those the location keys
            # left out of the pool, so each open label counts toward recall.
            drops, kept = _label_checks(conn, pending, settings, location, detail)
            rejected.update(drops)
            evidence.update(eligible_openings=candidates, ranked_openings=ranked[:max(RANK_DEPTHS)],
                            ranked_labels=sorted(watched.intersection(ranked)),
                            unpooled_labels=sorted(kept.difference(ranked)),
                            pool_size=len(ranked), embedded_pool=embedded, ranked=True, check_drops=rejected)
        elif evidence is not None:
            evidence["postings"] = index_store.match_postings(conn, list(versions.items()))
    return candidates
