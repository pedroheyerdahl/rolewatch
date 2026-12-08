"""Embed posting versions and rank open index openings against a Search Brief."""
import argparse
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from psycopg import sql

from .config import INDEX_WORKSPACE_ID
from .criteria import stage_brief
from .paid_usage import bind_provider_claim_check, embedding_cost_upper_bound, invoke_embedding, measure_spend
from .store import bind_workspace, db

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
QUERY_STEP = "index_match"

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
    WHERE (%(ids)s::bigint[] IS NULL OR p.id = ANY(%(ids)s))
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
    return embed(texts, step=QUERY_STEP) if any(texts) else []


def embed(texts, *, step=EMBEDDING_STEP):
    batch, vectors, size = [], [], 0
    for text in texts:
        encoded = text.encode()[:EMBEDDING_INPUT_BYTES]
        if size + len(encoded) > EMBEDDING_REQUEST_BYTES:
            vectors.extend(invoke_embedding(EMBEDDING_MODEL, batch, dimensions=EMBEDDING_DIMENSIONS,
                                            step=step))
            batch, size = [], 0
        batch.append(encoded.decode(errors="ignore"))
        size += len(encoded)
    if batch:
        vectors.extend(invoke_embedding(EMBEDDING_MODEL, batch, dimensions=EMBEDDING_DIMENSIONS, step=step))
    return vectors


def vector_text(vector):
    return "[" + ",".join(map(str, vector)) + "]"


def _versions_to_embed(conn, after, since):
    # A saved version can become current again without the crawl saving a new version.
    postings = sql.SQL(OPEN_POSTINGS) if since is None else sql.SQL("""
        SELECT version, posting FROM rolewatch_index.posting_versions WHERE seen_at >= %(since)s
        UNION ALL
        SELECT version, posting FROM ({reactivated}) p
    """).format(reactivated=sql.SQL(OPEN_POSTINGS) + sql.SQL(" AND o.current_version_since >= %(since)s"))
    page_key = sql.Identifier("id" if since is None else "version")
    return conn.execute(sql.SQL("""
        SELECT DISTINCT ON (p.{key}) p.{key} AS page_key, p.version, p.posting
        FROM ({postings}) p
        LEFT JOIN rolewatch_index.embeddings e ON e.version = p.version AND e.model = %(model)s
        WHERE p.{key} > %(after)s AND e.version IS NULL
        ORDER BY p.{key} LIMIT %(limit)s
    """).format(postings=postings, key=page_key), {
        "after": after, "since": since, "model": embedding_model(), "limit": EMBEDDING_BATCH,
    }).fetchall()


def embed_openings(*, since=None, check_cancelled=lambda: None, max_usd=None):
    """Return the count and cost of embedding missing versions, saving each batch before it advances."""
    after, total = (0 if since is None else ""), 0
    model = embedding_model()
    with bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(None), measure_spend() as spend:
        while True:
            check_cancelled()
            with db(control=True) as conn:
                page = _versions_to_embed(conn, after, since)
            cost = sum(spend.values())
            if not page:
                return total, cost
            rows = {row["version"]: row["posting"] for row in page}
            texts = [opening_text(posting, EMBEDDING_TEXT_CHARS) for posting in rows.values()]
            if max_usd is not None and cost + embedding_cost_upper_bound(EMBEDDING_MODEL, texts) > max_usd:
                raise RuntimeError(f"Embedding budget exhausted after {total} versions and ${cost:.4f}.")
            vectors = embed(texts)
            check_cancelled()
            with db(control=True) as conn, conn.cursor() as cur:
                cur.executemany("""
                    INSERT INTO rolewatch_index.embeddings (version, model, embedding)
                    VALUES (%s, %s, %s::vector)
                    ON CONFLICT (version) DO UPDATE SET model = excluded.model, embedding = excluded.embedding
                    WHERE rolewatch_index.embeddings.model <> excluded.model
                """, [(version, model, vector_text(vector))
                      for version, vector in zip(rows, vectors, strict=True)])
            after = page[-1]["page_key"]
            total += len(rows)


def rank_legs(engine, limit, brief_vectors, title_vectors, dense, lexical):
    if engine == "dense_per_title":
        return dense(title_vectors, limit)
    if engine == "dense":
        return dense(brief_vectors, limit)

    scores = defaultdict(float)
    # RRF ranks are over the whole pool, so a request for a smaller page keeps the same ordering.
    for ids in ([opening_id for opening_id, _ in dense(brief_vectors, None)], lexical()):
        for position, opening_id in enumerate(ids, 1):
            scores[opening_id] += 1 / (RRF_K + position)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:limit]


def rank_pool(conn, pool, params, brief, engine, limit, brief_vectors, title_vectors):
    def dense(vectors, depth):
        if not vectors:
            return []
        distances = sql.SQL(", ").join(sql.SQL("embedding <=> {}::vector").format(sql.Placeholder(f"v{i}"))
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

    return rank_legs(engine, limit, brief_vectors, title_vectors, dense, lexical)


def rank(brief, limit, opening_ids=None):
    """Return (opening ID, score) pairs from the whole open index or the given open subset."""
    ids = None if opening_ids is None else list(opening_ids)
    if limit <= 0 or ids == []:
        return []
    engine = RANKING_ENGINE
    with bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(None):
        vectors = query_vectors(brief, engine)
    params = {"model": embedding_model(), "ids": ids,
              "chars": EMBEDDING_TEXT_CHARS}
    with db(control=True, read_snapshot=True) as conn:
        return rank_pool(conn, RANK_POOL, params, brief, engine, limit, vectors, vectors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("embed",))
    parser.add_argument("--max-usd", help="Stop before the next batch could exceed this total.")
    args = parser.parse_args()
    try:
        max_usd = Decimal(args.max_usd) if args.max_usd is not None else None
        if max_usd is not None and (not max_usd.is_finite() or max_usd < 0):
            raise InvalidOperation
    except InvalidOperation:
        parser.error("--max-usd must be a finite nonnegative amount.")
    count, cost = embed_openings(max_usd=max_usd)
    print(f"Embedded {count} posting versions with {embedding_model()} for ${cost:.4f}.")


if __name__ == "__main__":
    main()
