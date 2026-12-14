"""Read-only idx-7 budget evidence from production SQL and completed provider batches."""
import argparse
import json
import re
import subprocess
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from openai import OpenAI

from .. import ai_steps, description_facts, index_facts_batch
from ..config import INDEX_WORKSPACE_ID

SQL_GATEWAY = Path(__file__).resolve().parents[3] / "ops/prod-sql.sh"

# Versions have no writer ID, and manual feeds can save before they record a step.
MANUAL_OVERLAP = """EXISTS (
    SELECT 1 FROM rolewatch_index.crawl_runs manual
    WHERE c.source_id=ANY(manual.source_ids)
      AND manual.started_at <= r.finished_at
      AND COALESCE(manual.finished_at,manual.lease_expires_at) >= r.started_at
)"""


def sql(query):
    # Queries only return aggregates. Keep posting text and per-posting identifiers inside PostgreSQL.
    return subprocess.run([str(SQL_GATEWAY), "--csv"], input=query, text=True, check=True, capture_output=True).stdout


def backlog(step, previous):
    return sql(f"""
        WITH keys AS MATERIALIZED (
            SELECT DISTINCT b.location_digest, v.read_digest
            FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
            JOIN rolewatch_index.version_board_facts b USING (opening_id,version)
            WHERE o.state='open' AND b.location_digest IS NOT NULL
        ), reads AS (
            SELECT a.read_digest IS NOT NULL AS saved,
                   EXISTS (SELECT FROM rolewatch_index.saved_facts b WHERE b.step_digest='{previous}'
                           AND b.read_digest IN (keys.location_digest,keys.read_digest)) AS previous
            FROM keys LEFT JOIN rolewatch_index.saved_facts a
              ON a.read_digest=keys.location_digest AND a.step_digest='{step}'
        )
        SELECT now() AS measured_at, count(*) AS distinct_open, count(*) FILTER (WHERE saved) AS saved_at_active_step,
               count(*) FILTER (WHERE NOT saved AND previous) AS unread_old_step_rereads,
               count(*) FILTER (WHERE NOT saved AND NOT previous) AS unread_other
        FROM reads
    """)


def crawl_sample(start, end):
    return sql(f"""
        SELECT r.slot, r.scope, r.state, count(c.source_id) AS attempted_sources,
               count(*) FILTER (WHERE c.state='complete' AND c.error IS NULL) AS complete_reads,
               count(*) FILTER (WHERE c.state='partial') AS partial_reads,
               count(*) FILTER (WHERE r.state='complete' AND {MANUAL_OVERLAP}) AS manual_overlap_sources,
               r.summary->>'left_unread' AS left_unread,
               min(c.finished_at) AS first_write, max(c.finished_at) AS last_write
        FROM rolewatch_index.crawl_runs r
        LEFT JOIN rolewatch_index.crawl_steps c ON c.run_id=r.id
        WHERE r.source_ids IS NULL AND r.slot >= '{start}' AND r.slot < '{end}'
        GROUP BY r.id ORDER BY r.slot,r.scope
    """)


def demand(step, start, end):
    # A read can commit several transactions or be resumed. Its run bounds all retained versions.
    return sql(f"""
        WITH reads AS MATERIALIZED (
            SELECT r.slot,r.scope,c.source_id,r.started_at,r.finished_at,s.kind,s.origin,s.created_at
            FROM rolewatch_index.crawl_runs r
            JOIN rolewatch_index.crawl_steps c ON c.run_id=r.id
            JOIN rolewatch_index.sources s ON s.id=c.source_id
            WHERE r.slot >= '{start}' AND r.slot < '{end}' AND r.state='complete' AND r.source_ids IS NULL
              AND NOT {MANUAL_OVERLAP}
        ), first_complete_reads AS (
            SELECT source_id,min(finished_at) AS first_complete
            FROM rolewatch_index.crawl_steps
            WHERE state='complete' AND error IS NULL
            GROUP BY source_id
        ), inputs AS MATERIALIZED (
            SELECT b.location_digest AS read_digest,v.seen_at,v.source_id,r.slot,r.scope,r.kind,
                   CASE WHEN first_complete < r.started_at THEN 'known_source'
                   WHEN first_complete IS NULL AND r.kind='jobtech' THEN 'incomplete_change_feed'
                   WHEN first_complete IS NULL THEN 'never_completed_source'
                   WHEN r.origin='discovery' THEN 'new_discovery_source'
                   ELSE 'initial_or_bulk_source' END AS cohort,
                   CASE WHEN r.origin='discovery' AND (first_complete IS NULL OR first_complete >= r.started_at)
                        THEN (r.created_at AT TIME ZONE 'UTC')::date END AS discovery_cohort_day
            FROM reads r
            LEFT JOIN first_complete_reads f ON f.source_id=r.source_id
            JOIN rolewatch_index.posting_versions v
              ON v.source_id=r.source_id AND v.seen_at BETWEEN r.started_at AND r.finished_at
            JOIN rolewatch_index.version_board_facts b USING (opening_id,version)
            WHERE b.location_digest IS NOT NULL
        ), first_in_sample AS (
            SELECT DISTINCT ON (read_digest) * FROM inputs ORDER BY read_digest,seen_at,source_id
        ), earlier_keys AS MATERIALIZED (
            SELECT DISTINCT b.location_digest AS read_digest
            FROM rolewatch_index.posting_versions v
            JOIN rolewatch_index.version_board_facts b USING (opening_id,version)
            WHERE v.seen_at < '{start}'
        )
        SELECT (i.slot AT TIME ZONE 'UTC')::date AS day,i.scope,i.kind,i.cohort,
               i.discovery_cohort_day,
               count(*) AS distinct_inputs,
               count(*) FILTER (WHERE a.saved_at <= i.seen_at) AS already_cached,
               count(*) FILTER (WHERE e.read_digest IS NOT NULL AND
                    (a.saved_at IS NULL OR a.saved_at > i.seen_at)) AS existing_inputs_due,
               count(*) FILTER (WHERE e.read_digest IS NULL AND
                    (a.saved_at IS NULL OR a.saved_at > i.seen_at)) AS newly_uncached,
               count(*) FILTER (WHERE e.read_digest IS NULL AND a.saved_at > i.seen_at) AS subsequently_saved
        FROM first_in_sample i
        LEFT JOIN earlier_keys e USING (read_digest)
        LEFT JOIN rolewatch_index.saved_facts a ON a.read_digest=i.read_digest AND a.step_digest='{step}'
        GROUP BY 1,2,3,4,5 ORDER BY 1,2,3,4,5
    """)


def discovery(start, end):
    return sql(f"""
        WITH source_reads AS (
            SELECT c.source_id,c.new_openings,c.seen,
                   row_number() OVER (PARTITION BY c.source_id ORDER BY c.finished_at,c.run_id) AS read_number
            FROM rolewatch_index.crawl_steps c
            JOIN rolewatch_index.sources s ON s.id=c.source_id
            WHERE s.origin='discovery' AND s.created_at >= '{start}' AND s.created_at < '{end}'
              AND (c.state='complete' OR c.seen>0)
              AND c.error IS DISTINCT FROM 'Superseded by a newer read of this source'
        ), cohorts AS (
            SELECT (s.created_at AT TIME ZONE 'UTC')::date AS day,count(*) AS added,
                   count(first.source_id) AS first_read_sources,
                   sum(first.new_openings) AS new_openings_on_first_read,
                   count(second.source_id) AS second_read_sources,
                   sum(second.new_openings) AS new_openings_on_second_read,
                   percentile_disc(0.5) WITHIN GROUP (ORDER BY second.seen) AS median_openings_on_second_read
            FROM rolewatch_index.sources s
            LEFT JOIN source_reads first ON first.source_id=s.id AND first.read_number=1
            LEFT JOIN source_reads second ON second.source_id=s.id AND second.read_number=2
            WHERE s.origin='discovery' AND s.created_at >= '{start}' AND s.created_at < '{end}'
            GROUP BY 1
        ), ledger AS (
            SELECT day,spent_dollars,reserved_dollars
            FROM rolewatch_control.daily_budgets
            WHERE workspace_id='{INDEX_WORKSPACE_ID}' AND budget='source_discovery'
              AND day >= '{start.date()}' AND day < '{end.date()}'
        )
        SELECT day,cohorts.added,cohorts.first_read_sources,cohorts.new_openings_on_first_read,
               cohorts.second_read_sources,cohorts.new_openings_on_second_read,cohorts.median_openings_on_second_read,
               ledger.spent_dollars,ledger.reserved_dollars
        FROM cohorts FULL OUTER JOIN ledger USING (day) ORDER BY 1
    """)


def batch_usage(rows):
    usage = Counter()
    total = Decimal(0)
    seen = set()
    for row in rows:
        key = row["custom_id"]
        if key in seen:
            continue
        result = index_facts_batch.result_usage(row)
        if result is None:
            continue
        seen.add(key)
        usage.update({"paid_reads": result.reported, "cache_hit_reads": result.cached_tokens > 0,
                      "cached_tokens": result.cached_tokens, "written_tokens": result.written_tokens,
                      "input_tokens": result.input_tokens, "output_tokens": result.output_tokens})
        if result.cost is None:
            usage["unpriced"] += 1
        else:
            total += result.cost
    return dict(usage) | {"accounted_requests": len(seen), "usage_dollars": str(total)}


def batch_evidence(client, batch_id):
    batch = client.batches.retrieve(batch_id)
    if batch.endpoint != description_facts.LOCATION_ENDPOINT or batch.status != "completed":
        raise ValueError(f"{batch_id} is {batch.status} at {batch.endpoint}. Need a completed Responses batch.")
    if client.files.retrieve(batch.input_file_id).filename != "location.jsonl":
        raise ValueError(f"{batch_id} did not use the index location input file.")

    def rows():
        for file_id in (batch.output_file_id, batch.error_file_id):
            if file_id:
                with client.files.with_streaming_response.content(file_id) as response:
                    for line in response.iter_lines():
                        if line:
                            yield json.loads(line)

    usage = batch_usage(rows())
    requested = batch.request_counts.total
    missing = requested - usage["accounted_requests"]
    paid = usage.get("paid_reads", 0)
    per_read = Decimal(usage["usage_dollars"]) / paid if paid and missing == 0 and not usage.get("unpriced") else None
    return usage | {"id": batch_id, "requested": requested, "completed": batch.request_counts.completed,
                    "failed": batch.request_counts.failed, "missing_usage": missing,
                    "dollars_per_paid_read": str(per_read) if per_read is not None else None}


def utc_day(value):
    return datetime.combine(date.fromisoformat(value), time.min, UTC)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    snapshot = commands.add_parser("backlog")
    snapshot.add_argument("--previous-step", default="", help="Previous location step digest, for the reread count")
    for command in ("sample", "demand", "discovery"):
        daily = commands.add_parser(command)
        daily.add_argument("start", type=utc_day, help="Inclusive UTC date")
        daily.add_argument("end", type=utc_day, help="Exclusive UTC date")
    batches = commands.add_parser("batch")
    batches.add_argument("ids", nargs="+", help="Production-confirmed location batch IDs")
    args = parser.parse_args(argv)
    step = ai_steps.digests((description_facts.LOCATION_STEP,))[description_facts.LOCATION_STEP]
    try:
        if args.command == "backlog":
            if args.previous_step and not re.fullmatch("[a-f0-9]{64}", args.previous_step):
                parser.error("Invalid --previous-step digest")
            print(backlog(step, args.previous_step), end="")
        elif args.command == "batch":
            with OpenAI(timeout=60, max_retries=0) as client:
                print(json.dumps([batch_evidence(client, batch_id) for batch_id in args.ids], indent=2))
        elif args.end <= args.start or args.end - args.start > timedelta(days=7):
            parser.error("Specify a positive window of at most seven UTC days")
        elif args.command == "sample":
            print(crawl_sample(args.start, args.end), end="")
        elif args.command == "demand":
            print(demand(step, args.start, args.end), end="")
        else:
            print(discovery(args.start, args.end), end="")
    except (ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc.stderr if isinstance(exc, subprocess.CalledProcessError) else exc}\n")


if __name__ == "__main__":
    main()
