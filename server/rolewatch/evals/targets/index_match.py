"""Compare index rankers on a frozen open index and saved Search Briefs."""
import argparse
import json
from collections import Counter, defaultdict
from datetime import timedelta
from itertools import batched
from math import sqrt
from pathlib import Path
from statistics import fmean
from time import perf_counter, sleep
from uuid import UUID

from openai import RateLimitError
from psycopg import sql

from ... import eligibility, index_cascade, index_match, index_store, store
from ...boards.facts import board_facts
from ...config import admin_subject
from ...criteria import stage_brief
from ...queues import CANONICAL_JOB, INBOX_ASSESSMENT, JOBS, SKIPPED, TO_REVIEW
from ...source_http import retry_after_seconds
from ..recordings import private_path, write_json
from ..scorecard import VISIBLE_OUTCOMES, completed, percentiles
from .profile_panel import read_panel

DEFAULT_DATASET = "tests/fixtures/index_match_eval.json"
DEPTHS = (5, 10, 50, *index_match.RANK_DEPTHS)
MIN_GAIN = .03
RECALL_FLOOR = .40
WILSON_95_Z = 1.959963984540054
QUERY_REPEATS = 5
RATE_LIMIT_DELAYS = (5, 10, 20, 40)
LENGTH_ARMS = {"current": (1, 1), "half": (1, 2), "double": (2, 1)}
SNAPSHOT_POOL = sql.SQL("SELECT id, title, description, embedding FROM match_snapshot")
BOARD_ELIGIBILITY_RULES = (eligibility.work_arrangements, eligibility.residence, eligibility.authorized,
                           eligibility.exclude_local_payroll, eligibility.employer_locations)


def cases(args):
    data, panel = read_panel(args, DEFAULT_DATASET)
    if data.get("private"):
        private_path(Path(args.dataset))
    for row in data["cases"]:
        board_eligibility = row.get("board_eligibility")
        if board_eligibility is not None and not data.get("private"):
            raise ValueError("A board-filtered panel must stay under private data/evals/.")
        arms = LENGTH_ARMS if data.get("private") and board_eligibility is None else ("current",)
        for arm in arms:
            case_id = f"{row['id']}-filtered" if board_eligibility is not None else f"{row['id']}-{arm}"
            yield {
                "id": case_id, "group": row["group"], "split": row["split"], "panel": panel,
                "input": {"brief": row["brief"], "snapshot": panel["digest"], "arm": arm},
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


def run(case):
    brief, arm = case["input"]["brief"], case["input"]["arm"]
    numerator, denominator = LENGTH_ARMS[arm]
    chars = index_match.EMBEDDING_TEXT_CHARS * numerator // denominator
    dense = index_match.query_vectors(brief, "dense")
    per_title = index_match.query_vectors(brief, "dense_per_title")
    rankings, latency = {}, {}
    filtered = case["board_eligibility"]
    eligible_ids = set(filtered["opening_ids"]) if filtered is not None else None
    with store.db(control=True) as conn:
        conn.execute("""CREATE TEMP TABLE match_snapshot (id bigint, title text, description text, embedding halfvec)
                        ON COMMIT DROP""")
        _fill_snapshot(conn, case["postings"], chars, case["retry"], eligible_ids)
        for _ in range(QUERY_REPEATS):
            for engine in index_match.ENGINES:
                name = engine if arm == "current" else f"{engine}_{chars}_chars"
                started = perf_counter()
                vectors = per_title if engine == "dense_per_title" else dense
                pairs = index_match.rank_pool(conn, SNAPSHOT_POOL, {"chars": chars}, brief, engine,
                                              max(DEPTHS), vectors)
                latency.setdefault(name, []).append(round((perf_counter() - started) * 1000, 3))
                rankings[name] = [opening_id for opening_id, _ in pairs]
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
            "after_check": after_check, "after_cut": None, "after_screening": None, "failed_checks": []}


def summary(rows):
    rows = [row for row in rows if completed(row)]
    quality = {"primary_errors": None, "primary_denominator": 0, "secondary_errors": None,
               "secondary_denominator": 0}
    engines = {}
    for name in dict.fromkeys(name for row in rows for name in row["engines"]):
        arms = [row for row in rows if name in row["engines"]]
        depths = {}
        # A saved baseline may predate newer depths, so compare only the depths every report holds.
        for depth in (depth for depth in map(str, DEPTHS) if all(depth in row["engines"][name]["depths"] for row in arms)):
            counts = [row["engines"][name]["depths"][depth] for row in arms]
            hits = sum(count["hits"] for count in counts)
            negatives = sum(count["known_negatives"] for count in counts)
            depths[depth] = _recall(hits, sum(count["total"] for count in counts)) | {
                "applied": _recall(sum(count["applied"]["hits"] for count in counts),
                                   sum(count["applied"]["total"] for count in counts)),
                "pool_out": sum(count["pool_out"] for count in counts),
                "known_negatives": negatives,
                "labeled_precision": hits / (hits + negatives) if hits + negatives else None,
            }
        engines[name] = {"depths": depths, "query_latency": percentiles(ms for row in arms for ms in row["query_latency_ms"][name])}
    quality["engines"] = engines
    if "dense" not in engines:
        return quality
    baseline = engines["dense"]["depths"]
    at_1000 = baseline["1000"]
    quality.update(primary_errors=at_1000["total"] - at_1000["hits"], primary_denominator=at_1000["total"],
                   secondary_errors=at_1000["known_negatives"],
                   secondary_denominator=sum(len(row["expected"]["negatives"])
                                             for row in rows if "dense" in row["engines"]))
    gates = {}
    for name in ("dense_per_title", "fused"):
        candidate = engines[name]["depths"]
        gain = candidate["1000"]["recall"] - baseline["1000"]["recall"] if baseline["1000"]["total"] else None
        no_loss = candidate["300"]["hits"] >= baseline["300"]["hits"]
        gates[name] = {"gain_at_1000": gain, "no_loss_at_300": no_loss,
                       "passed": gain is not None and no_loss and (candidate["1000"]["hits"] - baseline["1000"]["hits"]) >= MIN_GAIN * baseline["1000"]["total"]}
    best = max(engines[name]["depths"]["1000"]["recall"] or 0 for name in index_match.ENGINES)
    return quality | {"engine_gates": gates, "recall_floor_passed": best >= RECALL_FLOOR}


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    if not quality["engines"]:
        return []
    lines = []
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
        cursor.execute(sql.SQL("""
            SELECT p.id, p.posting, s.kind FROM ({postings}) p
            JOIN rolewatch_index.sources s ON s.id = p.source_id ORDER BY p.id
        """).format(postings=sql.SQL(index_match.OPEN_POSTINGS)))
        for row in cursor:
            posting = row["posting"]
            facts = board_facts(row["kind"], posting.get("raw"), posting)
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
        workspace = store.workspace_id_for_subject(admin_subject()) if admin_subject() else None
    if workspace is None:
        raise ValueError("Set ROLEWATCH_ADMIN_SUBJECT or pass --workspace for the owner of the saved brief.")
    with store.bind_workspace(workspace), store.db(read_snapshot=True) as conn:
        criteria = store.saved_criteria(conn)
        brief = stage_brief(criteria, "index_match")
        if not (brief["titles"] or brief["skills"]):
            raise ValueError("The selected workspace has no target work in its Search Brief.")
        postings = conn.execute(sql.SQL("""
            SELECT id, posting->>'title' AS title, left(coalesce(posting->>'description', ''), %s) AS description
            FROM ({postings}) p ORDER BY id
        """).format(postings=sql.SQL(index_match.OPEN_POSTINGS)), (index_match.EMBEDDING_TEXT_CHARS * 2,)).fetchall()
        labels = conn.execute(f"""
            WITH workspace_jobs AS (
                SELECT j.workspace_id,j.id,j.identity_keys,j.posting->>'key' AS posting_key,
                    CASE WHEN j.status = ANY(%s) THEN 'applied'
                         WHEN {SKIPPED} THEN 'negative'
                         WHEN {TO_REVIEW} AND {INBOX_ASSESSMENT} THEN 'visible' END AS label
                {JOBS}
                WHERE {CANONICAL_JOB}
            )
            SELECT o.id,
                bool_or(l.label = 'applied') AS applied,
                bool_or(l.label = 'negative') AS dismissed,
                bool_or(l.label = 'visible') AS visible
            FROM ({index_store.WORKSPACE_OPENINGS}) m JOIN workspace_jobs l
              ON (l.workspace_id,l.id)=(m.workspace_id,m.job_id)
            JOIN rolewatch_index.openings o ON o.id=m.opening_id
            WHERE l.label IS NOT NULL AND o.state = 'open'
            GROUP BY o.id ORDER BY o.id
        """, (list(store.APPLIED_STATUSES) + [store.UNKNOWN_APPLICATION_STAGE],)).fetchall()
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


def _spend(metrics):
    return sum(metrics.get("spend_usd", {}).values()) + sum(metrics.get("unreported_usd_upper_bound", {}).values())


def score_shadow(records, labels, dismissed, canonical):
    """Score a cut on its observed cohort, counting each opening once per workspace."""
    pairs, screened_positives, independently_labeled = {}, {}, {}
    independent_without_rank = set()
    observed_independent = set()
    check_drops, title_drops = [], []
    costs = defaultdict(list)
    match_latency, title_latency, screening_latency, discovery_latency, screening_wall = [], [], [], [], []
    paths, outcomes = Counter(), Counter()
    complete_runs = index_visible = discovery_visible = screened_candidates = 0
    index_labeled_visible = discovery_labeled_visible = 0
    for record in records:
        workspace, report = str(record["workspace_id"]), record["report"]
        candidates = {row["opening_id"]: row for row in report["candidates"]}
        stages = Counter(row["stage"] for row in candidates.values())
        complete = stages.keys() <= {"screened", "reused", "title_dropped"}
        ranks = record["ranks"]
        eligibility = {opening: position for position, opening in enumerate(report["eligible_openings"], 1)}
        checked_beyond_cut = set(report["checked_beyond_cut"])
        discovery = report["discovery"]
        positive_ids = {canonical.get(opening, opening) for opening in report["positives"]} - {
            canonical.get(opening, opening) for opening in dismissed.get(workspace, set())}
        manual_or_applied = {canonical.get(opening, opening) for opening, observed_at in labels.get(workspace, {}).items()
                             if observed_at is None or observed_at > record["created_at"]}
        observations = defaultdict(list)
        for opening, rank in ranks.items():
            identity = canonical.get(opening, opening)
            if identity not in positive_ids and identity not in manual_or_applied:
                continue
            candidate = candidates.get(opening, {})
            drop = report["check_drops"].get(str(opening))
            row = {"workspace": workspace, "opening_id": opening, "rank": rank, "check_drop": drop,
                   "eligible_position": eligibility.get(opening),
                   "candidate": opening in candidates, "stage": candidate.get("stage"),
                   "passed_title": opening in candidates and candidate.get("stage") not in ("title_dropped", "title_deferred"),
                   "checked": bool(drop) or opening in eligibility or rank <= min(report["checked_through"], max(index_match.RANK_DEPTHS))
                   or opening in checked_beyond_cut,
                   "visible": candidate.get("outcome") in VISIBLE_OUTCOMES}
            observations[identity].append(row)
            if drop:
                check_drops.append({**row, "run_id": str(record["run_id"])})
            if row["stage"] == "title_dropped":
                title_drops.append({**row, "run_id": str(record["run_id"])})
        independent_without_rank.update((workspace, identity) for identity in manual_or_applied - observations.keys())
        observed_independent.update((workspace, identity) for identity in manual_or_applied & observations.keys())
        for identity, aliases in observations.items():
            # One opening can reach the next stage through any of its aliases in this run.
            furthest = max(aliases, key=lambda row: (row["visible"], row["passed_title"], row["candidate"],
                                                   not row["check_drop"], row["checked"], -row["rank"]))
            row = {**furthest, "rank": min(alias["rank"] for alias in aliases),
                   "eligible_position": min((alias["eligible_position"] for alias in aliases
                                             if alias["eligible_position"] is not None), default=None)}
            key = workspace, identity
            pairs.setdefault(key, row)
            if complete:
                screened_positives.setdefault(key, row)
                if identity in manual_or_applied:
                    independently_labeled.setdefault(key, row)
        outcomes.update(stages)
        visible = sum(row.get("outcome") in VISIBLE_OUTCOMES for row in candidates.values())
        outcomes["visible"] += visible
        for name, ids in report["paths"]["discovery_only"].items():
            paths[name] += len(ids)
        for name in ("both", "index_only", "discovery_jobs", "already_decided"):
            paths[name] += len(report["paths"].get(name, ()))
        match_latency.append(report["matching"]["latency_ms"])
        title_latency.append(report["title_triage"]["latency_ms"])
        if not discovery.get("resumed"):
            discovery_latency.append(discovery["latency_ms"])
        if not complete:
            continue
        complete_runs += 1
        index_visible += visible
        discovery_visible += discovery["visible"]
        index_labeled_visible += sum(any(row["visible"] for row in aliases)
                                     for identity, aliases in observations.items() if identity in manual_or_applied)
        discovery_labeled_visible += len(positive_ids & manual_or_applied)
        screened_candidates += stages["screened"] + stages["reused"]
        if not report.get("screening_interrupted"):
            screening_wall.append(report["screening_ms"])
        screening_latency.extend(row["latency_ms"] for row in candidates.values() if "latency_ms" in row)
        screening_spend = sum(_spend(row) for row in candidates.values())
        kind = "repeat" if report["repeat"] else "first"
        costs[kind].append(_spend(report["matching"]) + _spend(report["title_triage"]) + screening_spend)
        costs["screening"].append(screening_spend)
        costs["title_triage"].append(_spend(report["title_triage"]))
        if not discovery.get("resumed"):
            costs["discovery"].append(_spend(discovery) + sum(_spend(row) for row in discovery["screening"]))

    positives = list(pairs.values())
    misses = [row for row in positives if not row["candidate"]]
    screened = list(screened_positives.values())
    workspaces = {row["workspace"] for row in positives}
    checked = [row for row in positives if row["checked"]]
    cut = _recall(sum(row["candidate"] for row in positives), len(positives))
    independent = list(independently_labeled.values())
    end_to_end = _recall(sum(row["visible"] for row in independent), len(independent))
    run_count = len(records)
    return {
        "runs": run_count, "screening_complete_runs": complete_runs,
        "screening_incomplete_runs": run_count - complete_runs,
        "workspaces": len(workspaces), "positive_count": len(positives),
        "after_ranking": {str(depth): _recall(sum(row["rank"] <= depth for row in positives),
                                             len(positives)) for depth in index_match.RANK_DEPTHS},
        "after_check": {**_recall(sum(not row["check_drop"] for row in checked), len(checked)),
                        "unchecked": len(positives) - len(checked)},
        "after_cut": cut,
        "after_check_by_cut": {
            str(depth): _recall(sum(row["eligible_position"] is not None and row["eligible_position"] <= depth
                                    for row in positives), len(positives)) for depth in index_match.SHADOW_CUTS
        },
        "missed_by_cut": {
            str(depth): [row for row in positives if row["eligible_position"] is None or row["eligible_position"] > depth]
            for depth in index_match.SHADOW_CUTS
        },
        "independent_labels_without_rank_evidence": len(independent_without_rank - observed_independent),
        "after_title_triage": _recall(sum(row["passed_title"] for row in positives), len(positives)),
        "after_screening": _recall(sum(row["visible"] for row in screened), len(screened)),
        "end_to_end_independent": end_to_end, "cut_misses": misses, "check_drops": check_drops,
        "title_triage_positive_drops": title_drops,
        "outcomes": dict(outcomes), "paths": dict(paths),
        "visible_per_run": {"index": index_visible / complete_runs if complete_runs else None,
                            "discovery": discovery_visible / complete_runs if complete_runs else None},
        "independently_labeled_visible_per_run": {
            "index": index_labeled_visible / complete_runs if complete_runs else None,
            "discovery": discovery_labeled_visible / complete_runs if complete_runs else None,
        },
        "spend_usd_per_run": {name: fmean(costs[name]) if costs[name] else None
                              for name in ("first", "repeat", "discovery", "title_triage", "screening")},
        "screening_visible_share": index_visible / screened_candidates if screened_candidates else None,
        "latency": {"match": percentiles(match_latency), "title_triage": percentiles(title_latency),
                    "screening_per_candidate": percentiles(screening_latency), "discovery": percentiles(discovery_latency),
                    "screening": percentiles(screening_wall)},
        "gates": {"cut_recall": len(positives) >= 200 and len(workspaces) >= 5 and cut["recall"] >= .90,
                  "end_to_end_recall": len(independent) >= 200 and len({row["workspace"] for row in independent}) >= 5
                  and end_to_end["recall"] >= .90,
                  "review_check_drops": bool(check_drops),
                  "no_title_triage_positive_drops": not title_drops,
                  "stop_for_sample_size": run_count >= 60 and len(positives) < 200,
                  "stop_for_match_p95": bool(match_latency) and percentiles(match_latency)["p95_ms"] > index_match.MATCH_P95_SECONDS * 1000},
    }


def shadow_report(days, hand_labels):
    with store.db(control=True, read_snapshot=True) as conn:
        records = conn.execute("""SELECT workspace_id,run_id,created_at,ranked_openings,report FROM index_matches
            WHERE created_at>=now()-%s ORDER BY created_at""", (timedelta(days=days),)).fetchall()
        workspaces = list({row["workspace_id"] for row in records})
        labels, dismissed = defaultdict(dict), defaultdict(set)
        for row in conn.execute(f"""
            WITH workspace_jobs AS (
                SELECT j.workspace_id,j.id,j.identity_keys,j.posting->>'key' AS posting_key,
                       max(e.recorded_at) AS applied, {SKIPPED} AS dismissed
                FROM jobs j LEFT JOIN application_events e ON (e.workspace_id,e.job_id)=(j.workspace_id,j.id)
                  AND e.status=ANY(%s) AND e.recorded_at>=now()-%s
                WHERE j.workspace_id=ANY(%s) AND ({SKIPPED} OR e.recorded_at IS NOT NULL) AND {CANONICAL_JOB}
                GROUP BY j.workspace_id,j.id
            )
            SELECT j.workspace_id,m.opening_id AS id,max(j.applied) AS applied,bool_or(j.dismissed) AS dismissed
            FROM ({index_store.WORKSPACE_OPENINGS}) m JOIN workspace_jobs j
              ON (j.workspace_id,j.id)=(m.workspace_id,m.job_id)
            GROUP BY j.workspace_id,m.opening_id
        """, ([*store.APPLIED_STATUSES, store.UNKNOWN_APPLICATION_STAGE], timedelta(days=days), workspaces)):
            workspace = str(row["workspace_id"])
            if row["dismissed"]:
                dismissed[workspace].add(row["id"])
            elif row["applied"]:
                labels[workspace][row["id"]] = row["applied"]
        for label in hand_labels:
            labels[str(UUID(label["workspace"]))][int(label["opening_id"])] = None
        seeds = {opening for group in labels.values() for opening in group}
        seeds.update(opening for group in dismissed.values() for opening in group)
        seeds.update(opening for row in records for opening in (row["report"] or {}).get("positives", ()))
        canonical = index_store.opening_aliases(conn, seeds)
        aliases = defaultdict(set)
        for opening, identity in canonical.items():
            aliases[identity].add(opening)
        buckets = defaultdict(list)
        states = Counter()
        for row in records:
            report = row["report"] or {}
            states[report.get("state", "pending")] += 1
            if report.get("route") != index_cascade.SCREENING_ROUTE or "candidates" not in report:
                continue
            wanted = set(report["positives"]) | labels[str(row["workspace_id"])].keys()
            wanted = {alias for opening in wanted for alias in aliases.get(canonical.get(opening), {opening})}
            row["ranks"] = {opening: position for position, opening in enumerate(row["ranked_openings"] or (), 1)
                            if opening in wanted}
            row["ranks"].update((int(opening), rank) for opening, rank in report["deeper_positive_ranks"].items()
                                if int(opening) in wanted)
            checked = set(report["eligible_openings"]) | {int(opening) for opening in report["check_drops"]}
            for opening in checked & wanted:
                row["ranks"].setdefault(opening, max(index_match.RANK_DEPTHS) + 1)
            buckets[report["cut"]].append(row)
        cohort = sorted((row for rows in buckets.values() for row in rows), key=lambda row: row["created_at"])
        comparison = score_shadow(cohort, labels, dismissed, canonical)
    return {"days": days, "states": dict(states),
            "cohort": {key: comparison[key] for key in ("runs", "workspaces", "positive_count", "after_check_by_cut",
                       "missed_by_cut", "independent_labels_without_rank_evidence")},
            "cuts": {str(cut): score_shadow(rows, labels, dismissed, canonical) for cut, rows in sorted(buckets.items())}}



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--build", type=Path)
    action.add_argument("--shadow-report", type=Path, help="Write an index cascade scorecard under data/evals/.")
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--labels", type=Path, help="Private JSON list of independently labeled positive workspace/opening_id pairs.")
    parser.add_argument("--workspace", type=UUID)
    parser.add_argument("--filtered", action="store_true", help="Freeze the prefiltered board eligibility pool.")
    args = parser.parse_args()
    if args.shadow_report:
        path = private_path(args.shadow_report)
        labels = json.loads(private_path(args.labels).read_text()) if args.labels else []
        write_json(path, shadow_report(args.days, labels))
        print(f"Saved the shadow scorecard to {path}.")
        return
    path = private_path(args.build / "panel.json")
    data = build(args.workspace, filtered=args.filtered)
    write_json(path, data)
    print(f"Saved {len(data['postings'])} openings and {len(data['cases'][0]['positives'])} positives to {path}.")


if __name__ == "__main__":
    main()
