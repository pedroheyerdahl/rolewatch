"""Replay the matcher against saved assessments for openings the user acted on."""
import argparse
import json

from psycopg import sql

from .queues import REAL_JOB
from .store import APPLIED_STATUSES, db, profile_data

APPLIED_STATUS_SQL = sql.SQL(", ").join(map(sql.Literal, APPLIED_STATUSES)).as_string()
# A rejection is an employer outcome. An explicit candidate skip is negative.
DECISION_CASE = f"""CASE WHEN j.status IN ({APPLIED_STATUS_SQL}) THEN 'consider'
                        WHEN j.status='Decided not to apply' THEN 'skip' END"""

# One comparison per opening, using the posting saved with the assessment.
# Use the last saved automatic screening from a run started by the first recorded decision,
# when a decision timestamp exists. Imports without timestamps keep unknown dates.
REPLAY_ROWS = f"""
WITH decisions AS (
 SELECT j.id, {DECISION_CASE} AS label,
        (SELECT min(e.recorded_at) FROM application_events e WHERE e.job_id=j.id
         AND e.status IN ({APPLIED_STATUS_SQL},'Decided not to apply')) AS decided_at
 FROM jobs j WHERE {REAL_JOB} AND ({DECISION_CASE}) IS NOT NULL
)
SELECT d.label, screening.stratum, screening.version, screening.input
FROM decisions d
JOIN LATERAL (
   SELECT a.version, a.input,
          CASE WHEN COALESCE(a.result->>'location_scope', a.input->'posting'->>'location_scope')='excluded'
                 OR a.result->>'outcome'='excluded' THEN 'excluded' ELSE 'inbox' END AS stratum
   FROM assessments a JOIN runs r ON r.id=a.run_id
   WHERE a.job_id=d.id AND r.kind IN ('live','search') AND a.input->>'mode' <> 'fixture'
     AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded','deferred')
     AND a.state IN ('complete','review','superseded') AND a.review IS NULL
     AND COALESCE(a.result->>'reviewed_by_user','false') <> 'true'
     AND (d.decided_at IS NULL OR r.created_at <= d.decided_at)
   ORDER BY r.created_at DESC, a.version LIMIT 1
) screening ON true
ORDER BY d.id
"""


def replay(rows, *, profile=None):
    """Full graph replay; model calls may incur charges."""
    import os
    from langgraph.checkpoint.memory import MemorySaver
    from .graph import build_graph

    if not os.getenv("ROLEWATCH_MODEL"):
        raise ValueError("Set ROLEWATCH_MODEL for a full graph replay.")
    graph = build_graph(MemorySaver())
    results = []
    for row in rows:
        envelope = row["input"]
        item = {"version": row["version"], "label": row["label"], "original_queue": row["stratum"]}
        try:
            output = graph.invoke(
                {"input": {"posting": envelope["posting"],
                           "profile": profile if profile is not None else envelope["profile"],
                           "mode": "model"}},
                {"configurable": {"thread_id": row["version"]}},
            )
            results.append({**item, "current": output.get("result", {}).get("outcome", "unavailable")})
        except Exception as exc:
            results.append({**item, "current": "unavailable", "error": str(exc)})
    return results


def replay_summary(rows):
    hidden = {"excluded"}
    visible = {"strong", "plausible", "needs_review", "deferred"}
    comparable = [row for row in rows if row["current"] in hidden | visible]
    considered = [row for row in comparable if row["label"] == "consider"]
    skipped = [row for row in comparable if row["label"] == "skip"]
    total_consider = sum(row["label"] == "consider" for row in rows)
    return {"labeled_consider": total_consider, "comparable_consider": len(considered),
            "original_screened_out": sum(row["original_queue"] == "excluded" for row in considered),
            "current_screened_out": sum(row["current"] in hidden for row in considered),
            "good_roles_recovered": sum(row["original_queue"] == "excluded" and row["current"] in visible for row in considered),
            "good_roles_lost": sum(row["original_queue"] == "inbox" and row["current"] in hidden for row in considered),
            "unavailable_consider": total_consider - len(considered), "comparable_skip": len(skipped),
            "original_unwanted_in_inbox": sum(row["original_queue"] == "inbox" for row in skipped),
            "current_unwanted_in_inbox": sum(row["current"] in visible for row in skipped),
            "resolved_labels": sum(row["label"] in ("consider", "skip") for row in rows),
            "history_size": len(rows)}


def main():
    parser = argparse.ArgumentParser(description="Replay the configured model on saved assessments. May incur provider charges.")
    parser.add_argument("--current-brief", action="store_true",
                        help="Replay using the current profile and Search Brief rather than the historical version.")
    args = parser.parse_args()
    with db() as conn:
        profile = profile_data(conn) if args.current_brief else None
        rows = conn.execute(REPLAY_ROWS).fetchall()
    if not rows:
        parser.error("No labeled decisions have a comparable screening.")
    try:
        results = replay(rows, profile=profile)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps({"summary": replay_summary(results), "items": results}, indent=2))


if __name__ == "__main__":
    main()
