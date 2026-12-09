"""Embed posting versions and rank open index openings against a Search Brief."""
import os
from collections import defaultdict
from itertools import batched
from decimal import Decimal, InvalidOperation

from openai import OpenAIError
from psycopg import sql

from . import description_facts, index_store
from .ai_steps import digests
from .config import INDEX_WORKSPACE_ID
from .criteria import stage_brief
from .eligibility import check
from .posting_facts import Fact, merge
from .paid_usage import PaidUsageLimit, bind_provider_claim_check, daily_budget, invoke_embedding
from .store import bind_workspace, db
from .telemetry import event, failure_reason

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 512
EMBEDDING_TEXT_CHARS = 2000
EMBEDDING_BATCH = 128
# UTF-8 byte limits bound tokens for a single input and a provider request.
EMBEDDING_INPUT_BYTES = 8000
EMBEDDING_REQUEST_BYTES = 280_000
POSTING_TEXT = "{title}\n{description}"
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
    SELECT o.id, o.current_version AS version, v.posting, v.source_id
    FROM rolewatch_index.openings o
    JOIN rolewatch_index.posting_versions v
        ON (v.opening_id, v.version) = (o.id, o.current_version)
    WHERE o.state = 'open'
"""

RANK_POOL = sql.SQL("""
    SELECT p.id, p.posting->>'title' AS title, p.posting->>'description' AS description, e.embedding
    FROM ({postings}) p
    LEFT JOIN rolewatch_index.embeddings e ON e.version = p.version AND e.model = %(model)s
    WHERE (%(ids)s::bigint[] IS NULL OR p.id = ANY(%(ids)s)) AND p.id NOT IN (SELECT unnest(%(excluded)s::bigint[]))
""").format(postings=sql.SQL(OPEN_POSTINGS))


def embedding_model():
    return f"{EMBEDDING_MODEL}:{EMBEDDING_DIMENSIONS}:{EMBEDDING_TEXT_CHARS}"


def opening_text(posting, chars):
    return POSTING_TEXT.format(title=posting["title"], description=(posting.get("description") or "")[:chars])


def query_vectors(brief, engine):
    brief = stage_brief(brief, "index_match")
    titles, skills = brief.get("titles", []), "\n".join(brief.get("skills", []))
    targets = titles if engine == "dense_per_title" and titles else ["\n".join(titles)]
    texts = [BRIEF_TEXT.format(title=title, skills=skills).strip() for title in targets]
    return embed(texts, step=QUERY_STEP)[0] if any(texts) else []


def _embedding_batches(texts):
    batch, size = [], 0
    for text in texts:
        encoded = text.encode()[:EMBEDDING_INPUT_BYTES]
        if size + len(encoded) > EMBEDDING_REQUEST_BYTES:
            yield batch
            batch, size = [], 0
        batch.append(encoded.decode(errors="ignore"))
        size += len(encoded)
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
    return conn.execute("""
        WITH pending AS MATERIALIZED (
            SELECT o.id, o.current_version AS version
            FROM rolewatch_index.openings o
            WHERE o.state = 'open' AND o.id > %(after)s AND NOT EXISTS (
                SELECT FROM rolewatch_index.embeddings e WHERE e.version = o.current_version AND e.model = %(model)s
            )
            ORDER BY o.id LIMIT %(limit)s
        )
        SELECT p.id, p.version, v.posting
        FROM pending p JOIN rolewatch_index.posting_versions v ON (v.opening_id, v.version) = (p.id, p.version)
        ORDER BY p.id
    """, {
        "after": after, "model": model, "limit": EMBEDDING_BATCH,
    }).fetchall()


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

    after, total = 0, 0
    model = embedding_model()
    with bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(None), daily_budget(EMBEDDING_BUDGET, dollars):
        while True:
            check_cancelled()
            with db(control=True) as conn:
                page = _versions_to_embed(conn, after, model)
            if not page:
                return total
            rows = {row["version"]: row["posting"] for row in page}
            versions = list(rows)
            texts = [opening_text(posting, EMBEDDING_TEXT_CHARS) for posting in rows.values()]
            offset = 0
            for batch in _embedding_batches(texts):
                check_cancelled()
                try:
                    vectors, _ = invoke_embedding(EMBEDDING_MODEL, batch, dimensions=EMBEDDING_DIMENSIONS,
                                                  step=EMBEDDING_STEP)
                except PaidUsageLimit as exc:
                    event("index_embedding_deferred", reason=exc.reason, embedded=total)
                    return total
                except OpenAIError as exc:
                    event("index_embedding_failed", level="warn", reason=failure_reason(exc), embedded=total)
                    return total
                check_cancelled()
                end = offset + len(batch)
                with db(control=True) as conn, conn.cursor() as cur:
                    cur.executemany("""
                        INSERT INTO rolewatch_index.embeddings (version, model, embedding)
                        VALUES (%s, %s, %s::halfvec)
                        ON CONFLICT (version) DO UPDATE SET model = excluded.model, embedding = excluded.embedding
                        WHERE rolewatch_index.embeddings.model <> excluded.model
                    """, [(version, model, vector_text(vector))
                          for version, vector in zip(versions[offset:end], vectors, strict=True)])
                total += len(batch)
                offset = end
            after = page[-1]["id"]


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


def rank(conn, brief, vectors, limit=None, *, opening_ids=None, excluded=()):
    """Return (opening ID, score) pairs from the open index in the caller's snapshot."""
    params = {"model": embedding_model(), "ids": opening_ids,
              "chars": EMBEDDING_TEXT_CHARS, "excluded": list(excluded)}
    return rank_pool(conn, RANK_POOL, params, brief, RANKING_ENGINE, limit, vectors)


def _check_posting(board, saved, location, detail, settings):
    # Board claims stay provisional until the description group that can contradict them has run.
    unread = {field: Fact(unread_cause="deferred")
              for step, groups in ((location, description_facts.LOCATION_GROUPS), (detail, description_facts.DETAIL_GROUPS))
              if step not in saved for group in groups for field in description_facts.GROUPS[group].fields}
    if unread:
        board = board.model_copy(update=unread)
    return check(merge(board, *(saved[step] for step in (location, detail) if step in saved)), settings)


def match(workspace, brief, settings, *, evidence=None, limit=None, discovery=None):
    """Rank the open index, then fill the cut with the first openings eligibility lets through.

    The caller owns provider billing. Only reads of workspace decisions bind the search workspace.
    """
    limit = MATCH_CANDIDATES if limit is None else limit
    if limit <= 0:
        return []
    engine = RANKING_ENGINE
    if discovery is None:
        with bind_workspace(workspace), db() as conn:
            excluded = index_store.decided_openings(conn)
    check_limit = max(limit, max(SHADOW_CUTS)) if discovery is not None else limit
    vectors = query_vectors(brief, engine)
    steps = digests([description_facts.LOCATION_STEP, description_facts.STEP])
    location = steps[description_facts.LOCATION_STEP]
    detail = steps[description_facts.STEP]
    candidates, versions, rejected = [], {}, {}
    with db(control=True, read_snapshot=True) as conn:
        if discovery is not None:
            excluded = sorted(set(index_store.opening_aliases(conn, discovery["decided"]).values()))
            mapped = index_store.discovery_openings(conn, discovery["found"])
            evidence.update(decided_openings=excluded, discovery_openings=mapped)
            positives = {opening for ids in mapped.values() for opening in ids}
        ranked = [opening for opening, _ in rank(conn, brief, vectors, excluded=excluded)]
        # An embedding backlog must not hide verified openings. Unranked openings follow ranked ones.
        embedded = len(ranked)
        ranked.extend(index_store.unranked_openings(conn, [*excluded, *ranked]))
        pending_positives = positives.intersection(ranked) if discovery is not None else set()
        checked = 0
        for page in batched(ranked, MATCH_PAGE):
            for row, board, saved in index_store.match_facts(conn, page, steps.values()):
                checked += 1
                opening = row["id"]
                result = _check_posting(board, saved, location, detail, settings)
                pending_positives.discard(opening)
                if result.outcome == "continue":
                    candidates.append(opening)
                    versions[opening] = row["version"]
                    if len(candidates) == check_limit:
                        break
                elif discovery is not None and (checked <= max(RANK_DEPTHS) or opening in positives):
                    rejected[str(opening)] = result.model_dump(mode="json", include={"criterion", "evidence"})
            if len(candidates) == check_limit:
                break
        if discovery is not None:
            # Diagnose discovery positives beyond the screening cut without walking the rest of the index.
            for page in batched(sorted(pending_positives), MATCH_PAGE):
                for row, board, saved in index_store.match_facts(conn, page, steps.values()):
                    result = _check_posting(board, saved, location, detail, settings)
                    if result.outcome == "excluded":
                        rejected[str(row["id"])] = result.model_dump(mode="json", include={"criterion", "evidence"})
            depth = max(RANK_DEPTHS)
            positive_ranks = {str(opening): position for position, opening in enumerate(ranked, 1)
                              if position > depth and opening in positives}
            evidence.update(ranked_openings=ranked[:depth], deeper_positive_ranks=positive_ranks,
                            eligible_openings=candidates[:max(SHADOW_CUTS)], pool_size=len(ranked), embedded_pool=embedded,
                            check_drops=rejected, checked_through=checked,
                            checked_beyond_cut=sorted(pending_positives))
        selected = candidates[:limit]
        if evidence is not None:
            evidence["postings"] = index_store.match_postings(conn, [(opening, versions[opening]) for opening in selected])
    return selected
