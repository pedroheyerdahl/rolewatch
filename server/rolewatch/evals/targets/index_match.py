"""Compare index rankers on a frozen open index and saved Search Briefs."""
import argparse
import json
from collections import Counter, defaultdict
from functools import partial
from itertools import batched
from math import sqrt
from pathlib import Path
from time import monotonic, perf_counter, sleep
from uuid import UUID

from openai import RateLimitError
from psycopg import sql

from ... import eligibility, index_cascade, index_match, index_text, index_version, store, workspace_store
from ...config import admin_subject
from ...criteria import criteria_from, stage_brief
from ...posting_facts import PostingFacts
from ...queues import APPLICATIONS, DECIDED, INBOX_ASSESSMENT, JOBS, SKIPPED, TO_REVIEW
from ...paid_usage import replay_provider_calls
from ...source_http import retry_after_seconds
from ..decision_set import BAD, DECISIONS_VERSION, GOOD
from ..recordings import CaseCalls, Recorder, RecordingMissing, private_path, write_json
from ..scorecard import completed, percentiles
from ._panel import read_panel

DEFAULT_DATASET = "tests/fixtures/index_match_eval.json"
ENGINES = ("dense", "dense_per_title", "fused")
RRF_K = 60
# The candidate cuts a backtest compares on one cohort.
RECALL_CUTS = (1000, 2000, 5000)
DEPTHS = (5, 10, 50, 300, 600, *RECALL_CUTS)
MATCH_P95_SECONDS = 10
MIN_GAIN = .03
RECALL_FLOOR = .40
SYNTHETIC_DEPTH = 10
SYNTHETIC_ENGINE = "dense_per_title"
WILSON_95_Z = 1.959963984540054
QUERY_REPEATS = 5
RATE_LIMIT_DELAYS = (5, 10, 20, 40)
BOARD_ELIGIBILITY_RULES = (eligibility.work_arrangements, eligibility.residence, eligibility.authorized,
                           eligibility.exclude_local_payroll, eligibility.employer_locations)


def cases(args):
    data, panel = read_panel(args.dataset)
    if data.get("private"):
        private_path(Path(args.dataset))
    for row in data["cases"]:
        board_eligibility = row.get("board_eligibility")
        if board_eligibility is not None and not data.get("private"):
            raise ValueError("A board-filtered panel must stay under private data/evals/.")
        suffix = "filtered" if board_eligibility is not None else "current"
        yield {
            "id": f"{row['id']}-{suffix}", "group": row["group"], "split": row["split"], "panel": panel,
            "input": {"brief": row["brief"], "snapshot": panel["digest"]},
            "postings": data["postings"], "retry": bool(data.get("private") and args.mode == "cache"),
            "expected": {field: row[field] for field in ("positives", "negatives", "applied")},
            "traffic": bool(data.get("private")),
            "workspace": UUID(row["group"]) if data.get("private") else None,
            "board_eligibility": board_eligibility,
            "policy": "board_eligibility_before_ranking" if board_eligibility is not None else None,
            "steps": (index_match.EMBEDDING_STEP, index_match.QUERY_STEP), "providers": ("openai",),
        }


def _embed_batch(texts, retry):
    for delay in RATE_LIMIT_DELAYS if retry else ():
        try:
            return index_match.embed(texts)[0]
        except RateLimitError as exc:
            if exc.code == "insufficient_quota":
                raise
            retry_after = retry_after_seconds(exc.response.headers.get("retry-after", ""), default=delay)
            sleep(min(60, max(delay, retry_after)))
    return index_match.embed(texts)[0]


def _fill_snapshot(conn, postings, chars, retry, eligible_ids):
    # Keep the full provider batches so filtered and unfiltered runs can share replies.
    for batch in batched(postings, index_match.EMBEDDING_BATCH):
        vectors = _embed_batch([index_match.opening_text(row, chars) for row in batch], retry)
        with conn.cursor().copy("COPY match_snapshot (id, title, description, embedding) FROM STDIN") as copy:
            for row, vector in zip(batch, vectors, strict=True):
                if eligible_ids is None or row["id"] in eligible_ids:
                    copy.write_row((row["id"], row["title"], row["description"][:chars], index_match.vector_text(vector)))


def fuse_ranks(dense, lexical, limit):
    scores = defaultdict(float)
    for order in (dense, lexical):
        for position, opening in enumerate(order, 1):
            scores[opening] += 1 / (RRF_K + position)
    return sorted(scores, key=lambda opening: (-scores[opening], opening))[:limit]


def rank_snapshot(conn, chars, brief, engine, limit, vectors):
    dense = []
    if vectors:
        distances = sql.SQL(", ").join(sql.SQL("embedding <=> {}::halfvec").format(sql.Placeholder(f"v{i}"))
                                       for i in range(len(vectors)))
        # Fusion uses ranks over the whole pool, including when it returns a smaller cut.
        params = {"depth": None if engine == "fused" else limit}
        params.update({f"v{i}": index_match.vector_text(v) for i, v in enumerate(vectors)})
        dense = [row["id"] for row in conn.execute(sql.SQL("""
            SELECT id, 1 - least({distances}) AS score
            FROM match_snapshot WHERE embedding IS NOT NULL
            ORDER BY score DESC, id LIMIT %(depth)s
        """).format(distances=distances), params)]
    if engine != "fused":
        return dense

    terms = " ".join([*brief.get("titles", []), *brief.get("skills", [])])
    lexical = conn.execute("""
        WITH terms AS (
            SELECT to_tsquery('simple', string_agg(quote_literal(term), ' | ')) AS query
            FROM unnest(tsvector_to_array(to_tsvector('simple', %(terms)s))) term
        ), documents AS (
            SELECT id, to_tsvector('simple', title || ' ' ||
                left(coalesce(description, ''), %(chars)s)) AS document
            FROM match_snapshot
        )
        SELECT id FROM documents, terms
        WHERE document @@ query
        ORDER BY ts_rank_cd(document, query) DESC, id
    """, {"terms": terms, "chars": chars})
    return fuse_ranks(dense, (row["id"] for row in lexical), limit)


def run(case):
    brief = case["input"]["brief"]
    chars = index_version.EMBEDDING_TEXT_CHARS
    dense = index_match.query_vectors(brief | {"titles": ["\n".join(brief.get("titles", []))]})
    per_title = index_match.query_vectors(brief)
    rankings, latency = {}, {}
    filtered = case["board_eligibility"]
    eligible_ids = set(filtered["opening_ids"]) if filtered is not None else None
    with store.db(control=True) as conn:
        conn.execute("""CREATE TEMP TABLE match_snapshot (id bigint, title text, description text, embedding halfvec)
                        ON COMMIT DROP""")
        _fill_snapshot(conn, case["postings"], chars, case["retry"], eligible_ids)
        for _ in range(QUERY_REPEATS):
            for engine in ENGINES:
                started = perf_counter()
                vectors = per_title if engine == "dense_per_title" else dense
                rankings[engine] = rank_snapshot(conn, chars, brief, engine, max(DEPTHS), vectors)
                latency.setdefault(engine, []).append(round((perf_counter() - started) * 1000, 3))
    return rankings, latency


def _recall(hits, total):
    if not total:
        return {"hits": hits, "total": total, "recall": None, "wilson_95": None}
    p, z = hits / total, WILSON_95_Z
    denominator = 1 + z * z / total
    middle = (p + z * z / (2 * total)) / denominator
    radius = z * sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return {"hits": hits, "total": total, "recall": p, "wilson_95": [max(0, middle - radius), min(1, middle + radius)]}


def score(case, output):
    rankings, latency = output
    expected = case["expected"]
    engines = {}
    for name, ranked in rankings.items():
        positions = {opening_id: rank for rank, opening_id in enumerate(ranked, 1)}
        positives = {str(i): positions.get(i) for i in expected["positives"]}
        depths = {}
        for depth in DEPTHS:
            kept = set(ranked[:depth])
            hits = len(kept.intersection(expected["positives"]))
            negatives = len(kept.intersection(expected["negatives"]))
            depths[str(depth)] = _recall(hits, len(expected["positives"])) | {
                "pool_out": len(kept), "applied": _recall(len(kept.intersection(expected["applied"])),
                                                        len(expected["applied"])),
                "known_negatives": negatives,
                "labeled_precision": hits / (hits + negatives) if hits + negatives else None,
            }
        engines[name] = {"depths": depths, "positive_ranks": positives}
    after_check = None
    if (filtered := case["board_eligibility"]) is not None:
        after_check = {"pool_size": len(filtered["opening_ids"]),
                       "positives": len(set(filtered["opening_ids"]).intersection(expected["positives"])),
                       "excluded_by_rule": filtered["excluded_by_rule"],
                       "excluded_positives": filtered["excluded_positives"]}
    return {"engines": engines, "query_latency_ms": latency, "pool_in": len(case["postings"]),
            "after_check": after_check, "failed_checks": []}


def summary(rows):
    rows = [row for row in rows if completed(row)]
    quality = {"primary_errors": None, "primary_denominator": 0, "secondary_errors": None,
               "secondary_denominator": 0}
    engines = {}
    if not rows:
        return quality | {"engines": engines}
    for name in ENGINES:
        depths = {}
        for depth in map(str, DEPTHS):
            counts = [row["engines"][name]["depths"][depth] for row in rows]
            hits = sum(count["hits"] for count in counts)
            negatives = sum(count["known_negatives"] for count in counts)
            depths[depth] = _recall(hits, sum(count["total"] for count in counts)) | {
                "applied": _recall(sum(count["applied"]["hits"] for count in counts),
                                   sum(count["applied"]["total"] for count in counts)),
                "pool_out": sum(count["pool_out"] for count in counts),
                "known_negatives": negatives,
                "labeled_precision": hits / (hits + negatives) if hits + negatives else None,
            }
        engines[name] = {"depths": depths, "query_latency": percentiles(ms for row in rows for ms in row["query_latency_ms"][name])}
    quality["engines"] = engines
    synthetic = all(row["split"] == "synthetic" for row in rows)
    engine, depth = (SYNTHETIC_ENGINE, str(SYNTHETIC_DEPTH)) if synthetic else ("dense", "1000")
    measured = engines[engine]["depths"][depth]
    quality.update(primary_errors=measured["total"] - measured["hits"], primary_denominator=measured["total"],
                   secondary_errors=measured["known_negatives"],
                   secondary_denominator=sum(len(row["expected"]["negatives"]) for row in rows))
    if synthetic:
        # A strong brief cannot offset a failed brief. The replay runner reads this failures map.
        quality["failures"] = {
            row["id"]: ["synthetic_recall"] for row in rows
            if (row["engines"][engine]["depths"][depth]["recall"] or 0) < RECALL_FLOOR
        }
        return quality
    baseline = engines["dense"]["depths"]
    gates = {}
    for name in ENGINES[1:]:
        candidate = engines[name]["depths"]
        gain = candidate["1000"]["recall"] - baseline["1000"]["recall"] if baseline["1000"]["total"] else None
        no_loss = candidate["300"]["hits"] >= baseline["300"]["hits"]
        gates[name] = {"gain_at_1000": gain, "no_loss_at_300": no_loss,
                       "passed": gain is not None and no_loss and (candidate["1000"]["hits"] - baseline["1000"]["hits"]) >= MIN_GAIN * baseline["1000"]["total"]}
    best = max(engines[name]["depths"]["1000"]["recall"] or 0 for name in ENGINES)
    return quality | {"engine_gates": gates, "recall_floor_passed": best >= RECALL_FLOOR}


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    if not quality["engines"]:
        return []
    lines = []
    if report["header"]["split"] == ["synthetic"]:
        lines.extend(["", f"Synthetic check: each brief must keep at least {RECALL_FLOOR:.0%} of its labeled "
                          f"positives in the first {SYNTHETIC_DEPTH} per-title dense results. "
                          "Primary errors count misses at that depth. Secondary errors count known negatives kept."])
    for item in report["items"]:
        if after := item.get("after_check"):
            lines.extend(["", f"Board eligibility kept {after['pool_size']:,} of {item['pool_in']:,} openings "
                          f"and {after['positives']} of {len(item['expected']['positives'])} positives."])
    lines.extend(["", "| Engine | Depth | Recall (Wilson 95%) | Applied recall | p50 / p95 query ms |",
                  "| --- | ---: | ---: | ---: | ---: |"])
    for name, result in quality["engines"].items():
        latency = result["query_latency"]
        for depth, stats in result["depths"].items():
            ci = stats["wilson_95"]
            recall = f"{stats['recall']:.1%} ({ci[0]:.1%}–{ci[1]:.1%})" if ci else "—"
            applied = stats["applied"]["recall"]
            applied_text = f"{applied:.1%}" if applied is not None else "—"
            lines.append(f"| {name} | {depth} | {recall} | {applied_text} | "
                         f"{latency['p50_ms']:.1f} / {latency['p95_ms']:.1f} |")
    return lines


def _board_eligibility(conn, settings, positives):
    """Freeze the board-only eligibility check from the same snapshot as the opening texts and labels."""
    opening_ids, excluded_positives, excluded_by_rule = [], {}, Counter()
    with conn.cursor(name="index_match_board_facts") as cursor:
        cursor.execute(f"""
            SELECT o.id,{index_version.BOARD_FACTS_COLUMNS}
            FROM rolewatch_index.openings o JOIN rolewatch_index.posting_versions v
                ON (v.opening_id,v.version)=(o.id,o.current_version)
            {index_version.BOARD_FACTS_JOIN}
            WHERE o.state='open' ORDER BY o.id
        """)
        for row in cursor:
            facts = PostingFacts.model_validate(index_version.board_facts_of(row))
            for rule in BOARD_ELIGIBILITY_RULES:
                evidence, _ = rule(facts, settings)
                if evidence:
                    excluded_by_rule[rule.__name__] += 1
                    if row["id"] in positives:
                        excluded_positives[str(row["id"])] = rule.__name__
                    break
            else:
                opening_ids.append(row["id"])
    return {"opening_ids": opening_ids, "excluded_by_rule": dict(excluded_by_rule),
            "excluded_positives": excluded_positives}


def build(workspace, *, filtered=False):
    """Freeze the current brief, open index inputs, and exact-identity labeled openings."""
    if workspace is None:
        workspace = workspace_store.workspace_id_for_subject(admin_subject()) if admin_subject() else None
    if workspace is None:
        raise ValueError("Set ROLEWATCH_ADMIN_SUBJECT or pass --workspace for the owner of the saved brief.")
    with store.bind_workspace(workspace), store.db(read_snapshot=True) as conn:
        criteria = workspace_store.saved_criteria(conn)
        brief = stage_brief(criteria, "index_match")
        if not (brief["titles"] or brief["skills"]):
            raise ValueError("The selected workspace has no target work in its Search Brief.")
        chars = index_version.EMBEDDING_TEXT_CHARS * 2
        postings = []
        # Streamed and clipped a page at a time: whole descriptions of every open posting don't fit in memory.
        with conn.cursor("open_postings") as rows:
            rows.execute(f"""
                SELECT o.id,jsonb_build_object('title',v.posting->'title') AS posting,vt.body AS description_body
                FROM rolewatch_index.openings o
                JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                {index_text.TEXT_JOIN}
                WHERE o.state='open' ORDER BY o.id""")
            for page in batched(rows, 1000):
                postings += [{"id": row["id"], "title": row["posting"]["title"],
                              "description": (row["posting"].get("description") or "")[:chars]}
                             for row in index_text.describe(conn, page)]
        labels = conn.execute(f"""
            WITH workspace_jobs AS (
                SELECT j.opening_id,
                    CASE WHEN {APPLICATIONS} THEN 'applied'
                         WHEN {SKIPPED} THEN 'negative'
                         WHEN {TO_REVIEW} AND {INBOX_ASSESSMENT} THEN 'visible' END AS label
                {JOBS}
            )
            SELECT o.id,
                bool_or(l.label = 'applied') AS applied,
                bool_or(l.label = 'negative') AS dismissed,
                bool_or(l.label = 'visible') AS visible
            FROM workspace_jobs l JOIN rolewatch_index.openings o ON o.id=l.opening_id
            WHERE l.label IS NOT NULL AND o.state = 'open'
            GROUP BY o.id ORDER BY o.id
        """).fetchall()
        row = {
            "id": "owner", "group": str(workspace), "split": "private", "brief": brief,
            "positives": [row["id"] for row in labels if row["applied"] or (row["visible"] and not row["dismissed"])],
            "negatives": [row["id"] for row in labels if row["dismissed"] and not row["applied"]],
            "applied": [row["id"] for row in labels if row["applied"]],
        }
        if not row["positives"]:
            raise ValueError("The restored index contains no labeled positives for this workspace.")
        if filtered:
            row["board_eligibility"] = _board_eligibility(conn, eligibility.Settings.model_validate(criteria),
                                                          set(row["positives"]))
    return {"version": "index-match-private-v1", "private": True, "postings": postings, "cases": [row]}


def score_audits(records, hand_labels):
    """Measure every cut on the first available ranking for each labeled workspace/opening pair."""
    positive_pairs = {(workspace, opening) for workspace, openings in hand_labels.items() for opening in openings}
    dismissed_pairs = set()
    positions, drops, checked = {}, {}, set()
    latencies = []
    for workspace, report in records:
        positive = set(report["positive"]) | hand_labels.get(workspace, set())
        dismissed = set(report["dismissed"]) - positive
        positive_pairs.update((workspace, opening) for opening in positive)
        dismissed_pairs.update((workspace, opening) for opening in dismissed)
        checked.update((workspace, opening) for opening in report["positive"] + report["dismissed"])
        for opening, drop in report["check_drops"].items():
            key = workspace, int(opening)
            drops.setdefault(key, {"workspace": workspace, "opening_id": int(opening), **drop})
        # A match that ranked counts its labels even when the location keys emptied the ranked pool. Older reports
        # mark a ranking by a nonempty embedded pool.
        if not (report.get("ranked") or report.get("embedded_pool")):
            continue
        latencies.append(report["latency_ms"])
        eligible = {opening: position for position, opening in enumerate(report["eligible_openings"], 1)}
        present = (set(report["ranked_openings"]) | set(report["ranked_labels"]) | eligible.keys()
                   | set(report.get("unpooled_labels", ())) | {int(opening) for opening in report["check_drops"]})
        for opening in (positive | dismissed) & present:
            positions.setdefault((workspace, opening), eligible.get(opening))

    dismissed_pairs -= positive_pairs
    observed_positive = positive_pairs & positions.keys()
    observed_dismissed = dismissed_pairs & positions.keys()
    workspaces = len({workspace for workspace, _ in observed_positive})
    sample_gate = workspaces >= 5 and len(observed_positive) >= 200
    cuts = {}
    for depth in RECALL_CUTS:
        kept = {pair for pair, position in positions.items() if position is not None and position <= depth}
        recall = _recall(len(observed_positive & kept), len(observed_positive))
        cuts[str(depth)] = {
            "recall": recall, "dismissed_excluded": _recall(len(observed_dismissed - kept), len(observed_dismissed)),
            "missed_positives": [{"workspace": workspace, "opening_id": opening}
                                 for workspace, opening in sorted(observed_positive - kept)],
            "recall_gate": sample_gate and recall["recall"] >= .90,
        }
    latency = percentiles(latencies)
    return {
        "runs": len(records), "positive_workspaces_with_ranking": workspaces,
        "strong_positives": len(positive_pairs),
        "strong_label_workspaces": len({workspace for workspace, _ in positive_pairs}),
        "positives_with_ranking": len(observed_positive),
        "positives_without_ranking": len(positive_pairs - observed_positive),
        "dismissed_labels": len(dismissed_pairs), "dismissed_with_ranking": len(observed_dismissed),
        "sample_gate": sample_gate,
        "positive_check_drops": [drops[pair] for pair in sorted(positive_pairs & drops.keys())],
        "positives_checked": len(positive_pairs & checked),
        "dismissed_check_excluded": _recall(len(dismissed_pairs & drops.keys()), len(dismissed_pairs & checked)),
        "cuts": cuts, "match_latency": latency,
        "match_latency_gate": latency["p95_ms"] <= MATCH_P95_SECONDS * 1000 if latencies else None,
    }


def _drop(result):
    return result.model_dump(mode="json", include={"criterion", "evidence"})


def _check_labels(conn, labels, settings, steps):
    drops, kept = {}, set()
    for (opening, _), result in index_match.checked_openings(conn, sorted(labels), settings, steps):
        if result.outcome == "excluded":
            drops[str(opening)] = _drop(result)
        else:
            kept.add(opening)
    return drops, kept


def _audit_ranking(conn, vectors, settings, steps, labels):
    limit, report_depth = max(RECALL_CUTS), max(DEPTHS)
    eligible, ranked, ranked_labels, drops = [], [], set(), {}
    pending = set(labels)
    pool_size = embedded = 0

    def observed_openings():
        nonlocal pool_size, embedded
        # Count the whole fetched page, even when the cut fills partway through checking it.
        for opening, score in index_match.ordered_candidates(conn, vectors, settings):
            pool_size += 1
            embedded += score is not None
            if pool_size <= report_depth:
                ranked.append(opening)
            if opening in labels:
                ranked_labels.add(opening)
            yield opening

    for position, ((opening, _), result) in enumerate(
        index_match.checked_openings(conn, observed_openings(), settings, steps, limit=limit), 1
    ):
        pending.discard(opening)
        if result.outcome == "continue":
            eligible.append(opening)
        elif opening in labels or position <= report_depth:
            drops[str(opening)] = _drop(result)
    label_drops, kept = _check_labels(conn, pending, settings, steps)
    return {
        "eligible_openings": eligible, "ranked_openings": ranked, "ranked_labels": sorted(ranked_labels),
        "unpooled_labels": sorted(kept - ranked_labels), "pool_size": pool_size, "embedded_pool": embedded,
        "ranked": True, "check_drops": drops | label_drops,
    }


def audit(workspace, labels, *, rank=True):
    """Use the current workspace brief to evaluate labeled openings against the shared index."""
    with store.bind_workspace(workspace):
        profile, settings = index_cascade.workspace_settings()
    started = monotonic()
    openings = labels["positive"] | labels["dismissed"]
    vectors = index_match.query_vectors(criteria_from(profile)) if rank else None
    steps = index_match.fact_steps()
    with store.db(control=True, read_snapshot=True) as conn:
        if rank:
            report = _audit_ranking(conn, vectors, settings, steps, openings)
        else:
            drops, _ = _check_labels(conn, openings, settings, steps)
            report = {"check_drops": drops}
    return {
        **report, "positive": sorted(labels["positive"]), "dismissed": sorted(labels["dismissed"]),
        "latency_ms": round((monotonic() - started) * 1000),
    }


def matching_labels(conn, decision_set=None):
    """Resolve current workspace decisions or a frozen panel to open postings. A positive wins a tie."""
    if decision_set is None:
        case_count = None
        rows = conn.execute(f"""
            SELECT o.id,CASE WHEN {SKIPPED} THEN 'dismissed' ELSE 'positive' END AS label
            FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id AND o.state='open'
            WHERE {DECIDED} OR j.restore_override IS NOT NULL""")
    else:
        if decision_set.get("version") != DECISIONS_VERSION:
            raise ValueError("Unsupported decision set version.")
        cases = {case["id"]: case for case in decision_set["cases"] if case["label"] in (GOOD, BAD)}
        case_count = len(cases)
        rows = conn.execute("""
            SELECT o.id,c.label FROM unnest(%s::text[],%s::text[],%s::text[]) c(job_id,posting_key,label)
            LEFT JOIN jobs j ON (j.workspace_id,j.id)=(%s::uuid,c.job_id)
            JOIN rolewatch_index.openings o ON o.state='open' AND o.id=COALESCE(j.opening_id,(
                SELECT min(p.opening_id) FROM rolewatch_index.posting_presence p
                WHERE p.posting_key=c.posting_key HAVING count(DISTINCT p.opening_id)=1))""",
            (list(cases), [case["posting"]["key"] for case in cases.values()],
             ["positive" if case["label"] == GOOD else "dismissed" for case in cases.values()],
             decision_set["workspace"]))
    labels = {"positive": set(), "dismissed": set()}
    for row in rows:
        labels[row["label"]].add(row["id"])
    labels["dismissed"] -= labels["positive"]
    return labels, case_count


def backtest(hand_labels, decision_set=None, query_replies=None):
    """Audit the current local index. Rank only with exact recorded query embeddings."""
    with store.db(control=True, read_snapshot=True) as conn:
        workspaces = {str(row["workspace_id"]) for row in conn.execute(f"""
            SELECT DISTINCT j.workspace_id FROM jobs j WHERE {DECIDED} OR j.restore_override IS NOT NULL
        """)}
        has_embeddings = conn.execute("""SELECT EXISTS (
            SELECT FROM rolewatch_index.open_postings p JOIN rolewatch_index.embeddings e ON e.text_digest=p.embedding_key
            WHERE e.model=%s
        ) AS found""", (index_match.embedding_model(),)).fetchone()["found"]
    recorder = Recorder("replay", query_replies, shared_replies=True, private=True) if query_replies else None

    def run(workspace, labels):
        if has_embeddings and recorder is not None:
            try:
                with replay_provider_calls(partial(recorder.observe, CaseCalls(workspace)), providers=("embedding",)):
                    return audit(UUID(workspace), labels) | {"ranking": "replayed"}
            except RecordingMissing:
                pass
        reason = "query_recording_missing" if has_embeddings else "posting_embeddings_missing"
        return audit(UUID(workspace), labels, rank=False) | {"ranking": reason}

    records, statuses = [], Counter()
    for workspace in sorted(workspaces | hand_labels.keys()):
        with store.bind_workspace(UUID(workspace)), store.db(read_snapshot=True) as conn:
            labels, _ = matching_labels(conn)
            # A hand label is a positive only while its opening is open in the index.
            labels["positive"].update(row["id"] for row in conn.execute("""
                SELECT id FROM rolewatch_index.openings WHERE state='open' AND id=ANY(%s)
            """, (list(hand_labels.get(workspace, ())),)))
        if labels["positive"] or labels["dismissed"]:
            report = run(workspace, labels)
            statuses[report["ranking"]] += 1
            records.append((workspace, report))
    result = {"ranking": dict(statuses), **score_audits(records, {})}
    if decision_set:
        workspace = str(UUID(decision_set["workspace"]))
        with store.db(control=True, read_snapshot=True) as conn:
            labels, cases = matching_labels(conn, decision_set)
        report = run(workspace, labels)
        result["decisions"] = {"ranking": report["ranking"], "labeled_cases": cases,
                               **score_audits([(workspace, report)], {})}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--build", type=Path)
    action.add_argument("--backtest", type=Path, help="Write a strong-label backtest under data/evals/.")
    parser.add_argument("--labels", type=Path, help="Private JSON list of independently labeled positive workspace/opening_id pairs.")
    parser.add_argument("--recorded-queries", type=Path, help="Private shared replay directory for exact query embeddings.")
    parser.add_argument("--decisions", type=Path, help="Private decisions.json to score alongside workspace labels.")
    parser.add_argument("--workspace", type=UUID)
    parser.add_argument("--filtered", action="store_true", help="Freeze the prefiltered board eligibility pool.")
    args = parser.parse_args()
    if args.backtest:
        path = private_path(args.backtest)
        hand_labels = defaultdict(set)
        if args.labels:
            for label in json.loads(private_path(args.labels).read_text()):
                hand_labels[str(UUID(label["workspace"]))].add(int(label["opening_id"]))
        decisions = json.loads(private_path(args.decisions).read_text()) if args.decisions else None
        recordings = private_path(args.recorded_queries) if args.recorded_queries else None
        write_json(path, backtest(hand_labels, decisions, recordings))
        print(f"Saved the scorecard to {path}.")
        return
    path = private_path(args.build / "panel.json")
    data = build(args.workspace, filtered=args.filtered)
    write_json(path, data)
    print(f"Saved {len(data['postings'])} openings and {len(data['cases'][0]['positives'])} positives to {path}.")


if __name__ == "__main__":
    main()
