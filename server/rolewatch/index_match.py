"""Embed posting versions and rank open index openings against a Search Brief."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import ContextVar, copy_context
from functools import cache
from itertools import batched, islice
from datetime import UTC, datetime
from decimal import Decimal
from time import monotonic
from typing import NamedTuple

from openai import OpenAIError
from psycopg import sql
from psycopg.errors import QueryCanceled

from . import description_facts, index_text, index_version, index_work
from .ai_steps import digests
from .config import INDEX_WORKSPACE_ID, daily_ceilings
from .content_hash import code_revision, digest
from .criteria import stage_brief
from .eligibility import check, location_keys, search_keys
from .index_version import READER_FILES, embedding_input, posting_text as opening_text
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

@cache
def location_keys_revision():
    """What the keys are computed with: the rules, the reader helpers they call on worksite labels, and the steps whose
    saved reads they hold. A change recomputes every open opening's keys and saves the ones that differ."""
    return digest([code_revision("eligibility.py", "utc_offsets.json", *READER_FILES), *fact_steps()])


# After a rules change the keys saved before it stay in use until the scans recompute them. The check on ranked pages
# applies the new rules at once, so for that time a search can only miss an opening the earlier rules left out.
# A new read of a posting's text makes its key stale at once: a scan saw every read saved by a transaction older than
# its snapshot horizon, so one beyond both the last complete scan and the key's own scan is not in the key.
# Postings share a few thousand key lists, so a search compares its own keys with each list once, before it ranks.
KEY_LISTS = """
    SELECT COALESCE(array_agg(id) FILTER (WHERE NOT keys && %(search_keys)s::text[]), '{}') AS excluded_lists,
           COALESCE(array_agg(id) FILTER (WHERE confirmed && %(search_keys)s::text[]), '{}') AS confirmed_lists
    FROM rolewatch_index.location_key_lists
"""
# Every open opening the search may rank. A posting is kept unless its keys, computed from the facts the check reads,
# leave out the search's keys, so one with no keys, or stale ones, is always kept. One is confirmed when its confirmed keys
# (eligibility.confirmed_keys) hold one of the search's keys; a confirmed posting is always a kept one.
POOL = """
    rolewatch_index.open_postings p
    LEFT JOIN rolewatch_index.location_keys k ON (k.opening_id, k.version) = (p.opening_id, p.version)
        AND k.opening_id <> ALL(%(stale)s::bigint[])
"""
KEPT = """
    p.opening_id <> ALL(%(excluded)s::bigint[]) AND (k.list_id = ANY(%(excluded_lists)s::uuid[])) IS NOT TRUE
"""
CONFIRMED = "COALESCE(k.list_id = ANY(%(confirmed_lists)s::uuid[]), false)"
# The openings likely to rank first, by how many bits their text's code differs from any query vector's. It reads the
# short codes of the whole pool in place of 2.6 GB of embeddings, which took 50 seconds from disk in production.
# Openings waiting for an embedding come last, so a backlog does not hide them.
FINALISTS = f"""
    SELECT p.opening_id AS id, p.embedding_key, {CONFIRMED} AS confirmed
    FROM {POOL} WHERE {KEPT}
    ORDER BY {{bits}} - CASE WHEN {CONFIRMED} THEN {{boost}} ELSE 0 END NULLS LAST, id
    LIMIT %(finalists)s
"""
# The pool best first, by 1 minus the least distance from its text to any query vector. It compares every embedding.
RANKED = f"""
    SELECT p.opening_id AS id, 1 - e.distance + CASE WHEN {CONFIRMED} THEN {{boost}} ELSE 0 END AS score
    FROM {POOL}
    LEFT JOIN (
        SELECT text_digest, {{distance}} AS distance FROM rolewatch_index.embeddings WHERE model = {{model}}
        OFFSET 0  -- Keeps PostgreSQL from looking up each opening's text by index: 90 seconds in production, against 9.
    ) e ON e.text_digest = p.embedding_key
    WHERE {KEPT} {{unscored}}
    ORDER BY score DESC NULLS LAST, id
    LIMIT %(depth)s
"""
# How far ahead a confirmed opening ranks: as if it were this much closer, in cosine similarity, to the brief. Facts
# that leave the location open mostly belong to on-site jobs elsewhere, so they rank behind equally close confirmed
# ones, never in place of them. Set on the 2026-12-11 recall check over the 2.1M-opening index (193 strong positives,
# 5 accounts): 0.14 kept the most at the cut while the confirmed openings scored below the candidates it reads still
# rank behind them.
CONFIRMED_BOOST = .14
# The same lead in code bits, fitted on 58,000 production embeddings (2026-12-23). A quarter more or less kept as many.
CONFIRMED_BITS = 64
# The first page of the order. Each later page is DEEPEN times as long, while the check still needs candidates. The first
# orders its finalists alone; a later one compares every embedding, since that many finalists would read most of them.
FIRST_DEPTH = 2 * MATCH_CANDIDATES
FINALISTS_PER_PLACE = 8
DEEPEN = 4
# A search's key lists run to thousands. PostgreSQL hashes them only in a plan made for their values. Over two million
# openings this memory keeps a search near 240 MB, where more was no faster. A parallel plan would hash the whole index
# in the shared memory its workers use, and the hosted container's 64 MB cannot hold it, which fails the search.
# The finalists' embeddings are scattered, so PostgreSQL asks the disk for many at once: 5 seconds in place of 38.
RANKING_SETTINGS = {"work_mem": "64MB", "plan_cache_mode": "force_custom_plan", "max_parallel_workers_per_gather": "0",
                    "effective_io_concurrency": "256"}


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


def _finish_embedding(conn, work):
    """Give these queued openings the code of an embedding saved after they were shown, then finish them.
    A saved code stays, so a migration to another embedding model must clear the codes with the embeddings."""
    # It skips an opening a crawl is saving, which queues it again: waiting for it could deadlock with the crawl.
    conn.execute("""WITH uncoded AS MATERIALIZED (SELECT opening_id FROM rolewatch_index.open_postings
                                                  WHERE opening_id=ANY(%s) AND code IS NULL FOR UPDATE SKIP LOCKED)
                    UPDATE rolewatch_index.open_postings p SET code=rolewatch_index.embedding_code(e.embedding)
                    FROM uncoded u, rolewatch_index.embeddings e
                    WHERE p.opening_id=u.opening_id AND e.text_digest=p.embedding_key""",
                 ([entry["opening_id"] for entry in work],))
    index_work.finish_opening_work(conn, "embeddings", work)


def embed_openings(check_cancelled):
    """Fill missing current embeddings for the queued open postings, saving each request before advancing. A page a
    stop or a failure cut short stays queued."""
    if not daily_ceilings(datetime.now(UTC).date())[1]:
        return 0

    before, total, error = index_work.NEWEST_WORK, 0, None
    model = embedding_model()
    pending = set()
    with (bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(None), daily_budget(EMBEDDING_BUDGET),
          ThreadPoolExecutor(max_workers=EMBEDDING_CONCURRENCY) as pool):
        with db(control=True) as conn:
            index_work.queue_all_on_change(conn, "embeddings", model)
        while error is None:
            check_cancelled()
            with db(control=True) as conn:
                if not (work := index_work.opening_work(conn, "embeddings", EMBEDDING_BATCH, before)):
                    break
                before = work[-1]["id"]
                if not (page := _versions_to_embed(conn, work, model)):
                    _finish_embedding(conn, work)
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
        _finish_embedding(conn, work)
    return offset, None


def _settle_pages(done, total, error):
    """Add the pages that finished. The first budget or provider error stops the pass, as it always has."""
    for future in done:
        saved, stopped_by = future.result()
        total += saved
        error = error or stopped_by
    return total, error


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


def _pool_params(conn, settings, *, excluded=()):
    lists, = bounded(conn, KEY_LISTS, {"search_keys": search_keys(settings)})
    # Pass the scan horizon as a value so PostgreSQL can estimate how few reads a recent scan missed.
    scan = bounded(conn, "SELECT snapshot_xmin FROM rolewatch_index.location_keys_scan", {})
    stale = bounded(conn, index_work.STALE_KEY_OPENINGS, {
        "steps": list(fact_steps()), "horizon": scan[0]["snapshot_xmin"],
    }) if scan else []
    return {"excluded": list(excluded), "excluded_lists": lists["excluded_lists"],
            "confirmed_lists": lists["confirmed_lists"], "stale": [row["opening_id"] for row in stale]}


def _least(measure, names):
    """The least of a measure over the query vectors."""
    return sql.SQL("least({})").format(sql.SQL(", ").join(sql.SQL(measure).format(sql.Placeholder(name)) for name in names))


def _first_page(conn, params, names):
    """The best FIRST_DEPTH of the finalists, scored by their embeddings."""
    query = sql.SQL(FINALISTS).format(
        bits=_least("p.code <~> rolewatch_index.embedding_code({}::halfvec)", names), boost=sql.Literal(CONFIRMED_BITS))
    finalists = bounded(conn, query, params | {"finalists": FINALISTS_PER_PLACE * FIRST_DEPTH})
    query = sql.SQL("""SELECT text_digest, {} AS distance FROM rolewatch_index.embeddings
                       WHERE text_digest = ANY(%(texts)s) AND model = {}""").format(
        _least("embedding <=> {}::halfvec", names), sql.Literal(embedding_model()))
    distances = {row["text_digest"]: row["distance"] for row in bounded(
        conn, query, params | {"texts": sorted({row["embedding_key"] for row in finalists})})}
    scored = [(row["id"], None if (distance := distances.get(row["embedding_key"])) is None
               else 1 - distance + (CONFIRMED_BOOST if row["confirmed"] else 0)) for row in finalists]
    return sorted(scored, key=lambda row: (row[1] is None, -(row[1] or 0), row[0]))[:FIRST_DEPTH]


def ordered_candidates(conn, vectors, settings, excluded=()):
    """Yield (opening ID, score) best first, ties by ID, then the openings with no embedding yet, whose score is None.
    Without vectors only those are left."""
    for name, value in RANKING_SETTINGS.items():
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))
    names = [f"vector{number}" for number in range(len(vectors))]
    params = _pool_params(conn, settings, excluded=excluded) | dict(zip(names, map(vector_text, vectors), strict=True))
    query = sql.SQL(RANKED).format(
        boost=sql.Literal(CONFIRMED_BOOST), model=sql.Literal(embedding_model()),
        distance=_least("embedding <=> {}::halfvec", names) if names else sql.SQL("NULL::float8"),
        unscored=sql.SQL("" if names else "AND e.text_digest IS NULL"))
    depth = FIRST_DEPTH
    while True:
        if names and depth == FIRST_DEPTH:
            rows = _first_page(conn, params, names)
        else:
            rows = [(row["id"], row["score"]) for row in bounded(conn, query, params | {"depth": depth})]
        yield from rows
        if len(rows) < depth:
            return
        params["excluded"] = params["excluded"] + [opening for opening, _ in rows]
        depth *= DEEPEN


# Indexes on the index's big tables: the lookups from a read text to the versions that carry it, and dedup's lookups by
# employer, role and places. Each builds CONCURRENTLY outside the migrations, since a build over millions of rows can
# outlast their statement timeout and a plain build would block the crawl's writes.
def search_indexes():
    return {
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
RETIRED_SEARCH_INDEXES = ("openings_role_places", "embeddings_ann_2c3e65913803", "posting_versions_embedding_key")


def ensure_search_indexes():
    """Drop retired search indexes, then build each missing one, replacing one an interrupted build left invalid.
    Returns the names built. One process builds at a time; another finds the lock held and leaves the build to it."""
    built = []
    with connect(current_conninfo(), autocommit=True) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(hashtext('index_match.search_indexes'))").fetchone()[0]:
            return built
        # Parallel builds need the host's small /dev/shm.
        conn.execute("SET statement_timeout = 0")
        conn.execute("SET max_parallel_maintenance_workers = 0")
        for name in RETIRED_SEARCH_INDEXES:
            conn.execute(sql.SQL("DROP INDEX CONCURRENTLY IF EXISTS rolewatch_index.{}").format(sql.Identifier(name)))
        for name, create in search_indexes().items():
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
            for row, board, saved in index_work.match_facts(conn, page, (location, detail))
            if row["batchable"]
            for facts in (index_facts(board, saved.get(location), saved.get(detail)),)]


def fact_steps():
    steps = digests([description_facts.LOCATION_STEP, description_facts.STEP])
    return steps[description_facts.LOCATION_STEP], steps[description_facts.STEP]


def checked_openings(conn, openings, settings, steps, *, limit=None, detail_candidates=None):
    """Check pages in order, stopping once enough openings pass when a cut is set."""
    location, detail = steps
    # Check a small page first and grow with the number checked, so a preview reads few facts it will not use.
    order = iter(openings)
    page_size = min(MATCH_PAGE, 2 * limit) if limit is not None else MATCH_PAGE
    checked = 0
    while page := tuple(islice(order, page_size)):
        checked += len(page)
        page_size = min(MATCH_PAGE, checked)
        for row, board, saved in index_work.match_facts(conn, page, steps):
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


class MatchResult(NamedTuple):
    postings: list[dict]
    ranking_cut: bool


def match(workspace, brief, settings, *, limit=None, rank_seconds=None, queue_fact_reads=True, focus_slots=None):
    """Return the ranked postings that pass eligibility in one read snapshot, then those of the companies the
    workspace covers that rank below the cut or have no rank yet. A ranking cut can return usable postings
    without exhausting the pool."""
    limit = MATCH_CANDIDATES if limit is None else limit
    rank_seconds = MATCH_SECONDS if rank_seconds is None else rank_seconds
    if limit <= 0:
        return MatchResult([], False)
    excluded = []
    if workspace is not None:
        with bind_workspace(workspace), db() as conn:
            excluded = index_work.decided_openings(conn)
    title_count = len(brief.get("titles", [])) if focus_slots and brief.get("skills") else 0
    vectors = query_vectors(brief, include_titles=True) if title_count else query_vectors(brief)
    focused = vectors[title_count:] if title_count else []
    if focused:
        vectors = vectors[:title_count]
    steps = fact_steps()
    detail_candidates = set() if queue_fact_reads else None
    with db(control=True, read_snapshot=True) as conn:
        ranking_cut = False

        def until_cut(order):
            nonlocal ranking_cut
            # Ending the order, rather than raising through the page checks, still checks the page it was filling.
            try:
                for opening, _ in order:
                    yield opening
            except RankingCut:
                ranking_cut = True

        def collect(vectors, count, excluded_ids):
            return [ref for ref, result in checked_openings(
                conn, until_cut(ordered_candidates(conn, vectors, settings, excluded_ids)), settings, steps,
                limit=count, detail_candidates=detail_candidates) if result.outcome == "continue"]

        deadline = monotonic() + rank_seconds
        focus_seconds = rank_seconds / 3 if focused else 0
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
        if ranking_cut:
            # Screen what was found rather than hold the snapshot. The next search ranks again.
            event("index_match_cut", level="warn", workspace_id=workspace and str(workspace), seconds=rank_seconds,
                  candidates=len(candidates), limit=limit)
        found = {opening for opening, _ in candidates}
        if workspace is not None:
            covered = index_work.covered_openings(conn, workspace, [*excluded, *found])
            candidates += [ref for ref, result in checked_openings(
                conn, covered, settings, steps, limit=limit, detail_candidates=detail_candidates)
                if result.outcome == "continue"]
        postings = [row | {"ranked": row["id"] in found} for row in index_work.match_postings(conn, candidates)]
    if detail_candidates is not None:
        # A ranked remote posting with no stated hiring area may name applicant requirements that place it.
        detail_due = [ref for row in postings if (ref := (row["id"], row["version"])) in detail_candidates
                      and description_facts.needs_detail_read(row["posting"]["description"])]
        if detail_due:
            with db(control=True) as conn:
                index_work.demand_detail_reads(conn, detail_due)
    return MatchResult(postings, ranking_cut)
