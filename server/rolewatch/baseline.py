"""Compare saved automatic screenings with recorded application decisions."""
import argparse
import json
from fastapi import APIRouter

from .calibration import validate
from .collector import ats_lead
from .queues import DECISION_CASE, REAL_JOB
from .store import db, profile_data

router = APIRouter(prefix="/api/baseline")

# One comparison per opening. A later rescan can change current_version after the candidate acts.
# Use the last saved automatic screening from a run started by the first recorded decision,
# when a decision timestamp exists. Imports without timestamps keep unknown dates.
HISTORY = f"""
WITH decisions AS (
 SELECT j.id, {DECISION_CASE} AS label,
        (SELECT min(e.recorded_at) FROM application_events e WHERE e.job_id=j.id
         AND e.status IN ('Submitted','Interviewing','Offer','Rejected','Decided not to apply')) AS decided_at
 FROM jobs j WHERE {REAL_JOB} AND ({DECISION_CASE}) IS NOT NULL
), history AS (
 SELECT d.*, screening.version, screening.stratum FROM decisions d
 LEFT JOIN LATERAL (
   SELECT a.version, CASE WHEN a.input->'posting'->>'location_scope'='excluded'
                          OR a.result->>'outcome' IN ('excluded','deferred') THEN 'excluded' ELSE 'inbox' END AS stratum
   FROM assessments a JOIN runs r ON r.id=a.run_id
   WHERE a.job_id=d.id AND r.kind IN ('live','search') AND a.input->>'mode' <> 'fixture'
     AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded','deferred')
     AND a.state IN ('complete','review','superseded') AND a.review IS NULL
     AND COALESCE(a.result->>'reviewed_by_user','false') <> 'true'
     AND (d.decided_at IS NULL OR r.created_at <= d.decided_at)
   ORDER BY r.created_at DESC, a.version LIMIT 1
 ) screening ON true
)
"""


def history_summary(conn):
    rows = conn.execute(HISTORY + """
        SELECT label,count(*) AS total,count(*) FILTER (WHERE stratum='inbox') AS inbox,
               count(*) FILTER (WHERE stratum='excluded') AS screened_out
        FROM history GROUP BY label""").fetchall()
    summary = {label: {"total": 0, "inbox": 0, "screened_out": 0} for label in ("consider", "skip")}
    for row in rows:
        summary[row["label"]] = {key: row[key] for key in ("total", "inbox", "screened_out")}
    return summary


def validation_report(conn):
    rows = conn.execute(HISTORY + """
        SELECT j.company,j.title,h.label,h.stratum,
               (SELECT min(r.created_at) FROM assessments a JOIN runs r ON r.id=a.run_id
                WHERE a.job_id=h.id) AS found_at
        FROM history h JOIN jobs j ON j.id=h.id""").fetchall()
    return validate(rows)


@router.get("")
def get_baseline():
    with db() as conn:
        return {"history": history_summary(conn), "ranking": validation_report(conn)}


def replay(rows, *, profile=None):
    """Full graph replay; model and embedding providers may incur charges."""
    import os
    from langgraph.checkpoint.memory import MemorySaver
    from .collector import _normalize, posting_location
    from .graph import build_graph

    if not os.getenv("ROLEWATCH_MODEL"):
        raise ValueError("Set ROLEWATCH_MODEL for a full graph replay.")
    graph = build_graph(MemorySaver())
    results = []
    for row in rows:
        envelope = row["input"]
        source, raw = envelope.get("baseline_source"), envelope.get("baseline_raw")
        item = {"version": row["version"], "label": row["label"], "original_queue": row["stratum"]}
        try:
            if source and isinstance(raw, dict):
                posting = _normalize(source, raw)
                posting.pop("raw", None)
                item["input_source"] = "frozen ATS fields"
            else:
                posting = envelope["posting"]
            if isinstance(raw, dict) and not source:
                _, workplace, location = posting_location(posting["key"].split(":", 1)[0], raw)
                posting = {**posting, "workplace": workplace, "location_evidence": location}
                item["input_source"] = "saved normalized posting"
            output = graph.invoke({"input": {"posting": posting, "profile": profile if profile is not None else envelope["profile"], "mode": "model"}},
                                  {"configurable": {"thread_id": row["version"]}})
            results.append({**item, "current": output.get("result", {}).get("outcome", "unavailable")})
        except Exception as exc:
            results.append({**item, "current": "unavailable", "error": str(exc)})
    return results


def replay_summary(rows):
    hidden = {"excluded", "deferred"}
    visible = {"strong", "plausible", "needs_review"}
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


def history_replay_rows(conn):
    rows = conn.execute(HISTORY + """
        SELECT h.label,h.stratum,h.version,a.input,
               CASE WHEN j.current_version=h.version THEN j.posting->'raw' END AS raw
        FROM history h JOIN assessments a ON a.version=h.version JOIN jobs j ON j.id=h.id
        ORDER BY h.id""").fetchall()
    for row in rows:
        posting = row["input"]["posting"]
        lead = ats_lead(posting["url"])
        if row["raw"] and lead:
            row["input"]["baseline_raw"] = row["raw"]
            row["input"]["baseline_source"] = {**lead[0], "name": posting["company"]}
    return rows


def main():
    parser = argparse.ArgumentParser(description="Compare matching with your recorded job decisions")
    parser.add_argument("--replay-model", action="store_true",
                        help="Run the configured model and embeddings on comparable cases. May incur provider charges.")
    parser.add_argument("--current-brief", action="store_true",
                        help="Replay using the current profile and Search Brief rather than the historical version.")
    args = parser.parse_args()
    if args.current_brief and not args.replay_model:
        parser.error("--current-brief requires --replay-model")
    with db() as conn:
        profile = profile_data(conn) if args.current_brief else None
        summary = {"history": history_summary(conn), "ranking": validation_report(conn)}
        rows = history_replay_rows(conn) if args.replay_model else []
    if args.replay_model:
        if not rows:
            parser.error("No labeled decisions have a comparable screening.")
        try:
            results = replay(rows, profile=profile)
        except ValueError as exc:
            parser.error(str(exc))
        summary.update(summary=replay_summary(results), items=results)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
