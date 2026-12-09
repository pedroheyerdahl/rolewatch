"""Embed posting versions and rank open index openings against a Search Brief."""
import os
from collections import defaultdict
from functools import cache
from hashlib import sha256
from itertools import batched, combinations
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openai import OpenAIError
from psycopg import sql

from . import description_facts, index_store
from .ai_steps import digests
from .config import INDEX_WORKSPACE_ID
from .countries import COUNTRIES
from .criteria import WORK_ARRANGEMENTS, stage_brief
from .eligibility import UTC_OFFSETS, Settings, allowed_modes, check, inside
from .index_version import (BOARD_FACTS_REVISION, EMBEDDING_INPUT_BYTES as EMBEDDING_INPUT_BYTES, EMBEDDING_TEXT_CHARS,
                            POSTING_TEXT as POSTING_TEXT, embedding_input, posting_text as opening_text)
from .posting_facts import Fact, PostingFacts, merge
from .paid_usage import PaidUsageLimit, bind_provider_claim_check, daily_budget, invoke_embedding
from .store import bind_workspace, db
from .telemetry import event, failure_reason

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 512
EMBEDDING_BATCH = 128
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

# Settings the location keys are computed against: every set of allowed work modes. A residence names a country.
MODE_SETS = tuple(modes for size in range(1, len(WORK_ARRANGEMENTS) + 1)
                  for modes in combinations(sorted(WORK_ARRANGEMENTS), size))
NO_RESIDENCE, OTHER_RESIDENCE = "-", "*"
LOCATION_RULES = ("work_arrangements", "residence")
# Keys follow the rules and the facts they read: the board reader and the location read. A change to any of them
# recomputes every key.
KEYS_CODE_REVISION = sha256("\n".join([
    BOARD_FACTS_REVISION, *(sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
                            for name in ("eligibility.py", "posting_facts.py", "index_match.py", "countries.json",
                                         "utc_offsets.json")),
]).encode()).hexdigest()


@cache
def location_keys_revision():
    return sha256(f"{KEYS_CODE_REVISION}\n{fact_steps()[0]}".encode()).hexdigest()


# A posting is kept unless its saved keys, computed from the facts the check reads, leave out the search's keys.
# A posting with no current keys, such as one whose description is not read yet, is always kept.
KEPT_BY_LOCATION = """NOT EXISTS (
    SELECT FROM rolewatch_index.location_keys k
    WHERE (k.opening_id, k.version) = (p.id, p.version) AND k.revision = %(keys_revision)s
      AND k.board_read = (p.board_facts_revision IS NOT DISTINCT FROM %(board_revision)s)
      AND NOT (k.keys && %(search_keys)s::text[])
)"""

RANK_POOL = sql.SQL("""
    SELECT p.id, p.posting->>'title' AS title, p.posting->>'description' AS description, e.embedding
    FROM ({postings}) p
    LEFT JOIN rolewatch_index.embeddings e ON e.text_digest = p.embedding_key AND e.model = %(model)s
    WHERE (%(ids)s::bigint[] IS NULL OR p.id = ANY(%(ids)s)) AND p.id NOT IN (SELECT unnest(%(excluded)s::bigint[]))
      AND {kept}
""").format(postings=sql.SQL(OPEN_POSTINGS), kept=sql.SQL(KEPT_BY_LOCATION))


def embedding_model():
    return f"{EMBEDDING_MODEL}:{EMBEDDING_DIMENSIONS}:{EMBEDDING_TEXT_CHARS}"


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
    return conn.execute("""
        SELECT o.id,v.embedding_key,v.posting
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
        WHERE o.state='open' AND o.id > %(after)s AND NOT EXISTS (
            SELECT FROM rolewatch_index.embeddings e WHERE e.text_digest=v.embedding_key AND e.model=%(model)s
        )
        ORDER BY o.id LIMIT %(limit)s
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
            rows = {row["embedding_key"]: row["posting"] for row in page}
            keys = list(rows)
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
                        INSERT INTO rolewatch_index.embeddings (text_digest, model, embedding)
                        VALUES (%s, %s, %s::halfvec)
                        ON CONFLICT DO NOTHING
                    """, [(key, model, vector_text(vector))
                          for key, vector in zip(keys[offset:end], vectors, strict=True)])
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


def _pool_params(settings, *, opening_ids=None, excluded=()):
    return {"model": embedding_model(), "ids": opening_ids, "chars": EMBEDDING_TEXT_CHARS, "excluded": list(excluded),
            "keys_revision": location_keys_revision(), "board_revision": BOARD_FACTS_REVISION,
            "search_keys": search_keys(settings)}


def rank(conn, brief, vectors, settings, limit=None, *, opening_ids=None, excluded=()):
    """Return (opening ID, score) pairs from the open index in the caller's snapshot, leaving out the openings
    whose location keys rule out the search."""
    params = _pool_params(settings, opening_ids=opening_ids, excluded=excluded)
    return rank_pool(conn, RANK_POOL, params, brief, RANKING_ENGINE, limit, vectors)


def unranked(conn, settings, ranked_or_excluded):
    """Open openings without an embedding yet, which the location keys keep, so an embedding backlog hides none."""
    rows = conn.execute(sql.SQL("SELECT id FROM ({pool}) p WHERE embedding IS NULL ORDER BY id").format(pool=RANK_POOL),
                        _pool_params(settings, excluded=ranked_or_excluded))
    return [row["id"] for row in rows]


def index_facts(board, saved, location, detail):
    """The facts the check reads: board claims stay provisional until the description group that can contradict
    them has run."""
    unread = {field: Fact(unread_cause="deferred")
              for step, groups in ((location, description_facts.LOCATION_GROUPS), (detail, description_facts.DETAIL_GROUPS))
              if step not in saved for group in groups for field in description_facts.GROUPS[group].fields}
    if unread:
        board = board.model_copy(update=unread)
    return merge(board, *(saved[step] for step in (location, detail) if step in saved))


def _check_posting(board, saved, location, detail, settings):
    return check(index_facts(board, saved, location, detail), settings)


def _key(modes, residence):
    return f"{'+'.join(sorted(modes))}:{residence}"


def search_keys(settings):
    """The keys a search matches: its allowed modes with its residence, or with any residence the facts never name."""
    modes = allowed_modes(settings)
    if not settings.residence:
        return [_key(modes, NO_RESIDENCE)]
    return [_key(modes, settings.residence), _key(modes, OTHER_RESIDENCE)]


def location_keys(facts: PostingFacts) -> list[str] | None:
    """The searches the location rules keep a posting for, by running the check itself for every set of allowed
    modes and every residence that can decide differently. None when it is kept for every search.

    The rules compare a residence only with the countries the facts name and with stated UTC ranges, so one country
    the facts never name and no range holds decides for every such country. Other settings never turn a location
    exclusion into a pass, so keys that leave out a search are evidence the check excludes it too."""
    options = facts.work_options.claims
    named = {country for claim in options for country in (
        *(claim.value.hiring_area if isinstance(claim.value.hiring_area, list) else ()),
        *(claim.value.worksite_countries or ()))}
    named |= {claim.value.country for claim in facts.application_requirements.claims if claim.value.country}
    if ranges := [claim.value.located_utc_range for claim in options if claim.value.located_utc_range]:
        named |= {country for country in COUNTRIES["names"]
                  if country not in UTC_OFFSETS or any(inside(country, utc_range) for utc_range in ranges)}
    other = next((country for country in COUNTRIES["names"] if country not in named), None)

    def kept(modes, residence):
        result = check(facts, Settings(work_arrangements=list(modes), residence=residence))
        return result.outcome == "continue" or result.criterion not in LOCATION_RULES

    keys, everywhere = [], True
    for modes in MODE_SETS:
        anywhere = [_key(modes, NO_RESIDENCE)] if kept(modes, None) else []
        if other is not None and kept(modes, other):
            # A search from any country the facts never name matches this key, so the named ones need none.
            countries = [_key(modes, OTHER_RESIDENCE)]
        else:
            countries = [_key(modes, country) for country in sorted(named) if kept(modes, country)]
        everywhere &= bool(anywhere) and (countries[:1] == [_key(modes, OTHER_RESIDENCE)] or
                                          other is None and len(countries) == len(named))
        keys += anywhere + countries
    return None if everywhere else keys


def fact_steps():
    steps = digests([description_facts.LOCATION_STEP, description_facts.STEP])
    return steps[description_facts.LOCATION_STEP], steps[description_facts.STEP]


def _label_drops(conn, openings, settings, location, detail):
    drops = {}
    for page in batched(sorted(openings), MATCH_PAGE):
        for row, board, saved in index_store.match_facts(conn, page, (location, detail)):
            result = _check_posting(board, saved, location, detail, settings)
            if result.outcome == "excluded":
                drops[str(row["id"])] = result.model_dump(mode="json", include={"criterion", "evidence"})
    return drops


def check_labels(openings, settings):
    """Audit known postings even when replay data cannot support ranking."""
    with db(control=True, read_snapshot=True) as conn:
        return _label_drops(conn, openings, settings, *fact_steps())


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
        pending = watched.intersection(ranked) if audit else set()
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
            # Audit every labeled opening, including those ranked below the last cut.
            rejected.update(_label_drops(conn, pending, settings, location, detail))
            evidence.update(eligible_openings=candidates, ranked_openings=ranked[:max(RANK_DEPTHS)],
                            ranked_labels=sorted(watched.intersection(ranked)),
                            pool_size=len(ranked), embedded_pool=embedded, check_drops=rejected)
        elif evidence is not None:
            evidence["postings"] = index_store.match_postings(conn, list(versions.items()))
    return candidates
