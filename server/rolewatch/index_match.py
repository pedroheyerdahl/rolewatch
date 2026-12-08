"""Match a workspace's Search Brief against the shared job index by embedding similarity."""
import argparse
import json
from collections import Counter
from contextlib import contextmanager
from datetime import timedelta

from . import index_store
from .config import INDEX_WORKSPACE_ID
from .criteria import allowed_work_arrangements
from .graph import screening_call_guard
from .paid_usage import bind_provider_claim_check, invoke_embedding, measure_spend
from .queues import COMPANY_NAME_KEY_SQL
from .evals.scorecard import VISIBLE_OUTCOMES
from .store import bind_workspace, db

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 512
# Many descriptions open with employer boilerplate, so the title leads the text.
EMBEDDING_TEXT_CHARS = 2000
EMBEDDING_BATCH = 256
MATCH_CANDIDATES = 300

# Cheap structured filters run first and drop only known conflicts, the same ones screening's rules apply:
# a structured hybrid or on-site arrangement for a remote-only brief, explicit hiring countries without the
# residence, and a published annual maximum in the brief's currency below its minimum (graph.facts_gate).
MATCH_SQL = f"""
WITH decided AS (
    SELECT o.id FROM rolewatch_index.openings o
    WHERE o.identity_keys && ARRAY(SELECT DISTINCT unnest(j.identity_keys) FROM jobs j
                                   WHERE j.status<>'Not applied yet' AND j.identity_keys IS NOT NULL)
)
SELECT o.id FROM rolewatch_index.openings o
JOIN rolewatch_index.embeddings e ON e.opening_id=o.id
JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
WHERE o.state='open'
  AND NOT (%(remote_only)s AND o.nonremote)
  AND (%(residence)s::text IS NULL OR o.applicant_countries IS NULL OR %(residence)s=ANY(o.applicant_countries))
  AND e.model=%(model)s AND e.embedded_at<=%(until)s
  AND (%(since)s::timestamptz IS NULL OR e.embedded_at>%(since)s)
  AND NOT EXISTS (SELECT FROM employer_exclusions x WHERE x.name={COMPANY_NAME_KEY_SQL.format('o.employer')})
  AND o.id NOT IN (SELECT id FROM decided)
  AND (%(salary_minimum)s::numeric IS NULL OR v.posting#>>'{{salary_cap,currency}}' IS DISTINCT FROM %(pay_currency)s
       OR (v.posting#>>'{{salary_cap,annual_maximum}}')::numeric>=%(salary_minimum)s)
ORDER BY e.embedding <=> %(brief)s::vector, o.id
LIMIT %(limit)s
"""


def embedding_model():
    """The stored model key. A new model or dimension re-embeds every opening."""
    return f"{EMBEDDING_MODEL}:{EMBEDDING_DIMENSIONS}"


def opening_text(posting):
    return f"{posting['title']}\n{(posting.get('description') or '')[:EMBEDDING_TEXT_CHARS]}"


def brief_text(brief):
    """The brief's target work: example titles and the responsibilities sought. Avoided work is left out."""
    return "\n".join([*brief["titles"], *brief["skills"]])


def embed(texts, *, step):
    return invoke_embedding(EMBEDDING_MODEL, texts, dimensions=EMBEDDING_DIMENSIONS, step=step)


@contextmanager
def index_ledger():
    """Charge paid calls to the index workspace, outside every user's budget, allowance, and run claim."""
    guard = screening_call_guard.set(None)
    try:
        with bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(None):
            yield
    finally:
        screening_call_guard.reset(guard)


def embed_openings():
    """Embed each open opening the current model has not embedded, once. Returns how many were embedded."""
    model, after, total = embedding_model(), 0, 0
    with index_ledger():
        while True:
            with db(control=True) as conn:
                rows = index_store.openings_to_embed(conn, model, after, EMBEDDING_BATCH)
            if not rows:
                return total
            vectors = embed([opening_text(row["posting"]) for row in rows], step="index_embedding")
            with db(control=True) as conn:
                index_store.save_embeddings(conn, model, zip((row["id"] for row in rows), vectors))
            after = rows[-1]["id"]
            total += len(rows)


def match(brief, since, until):
    """Rank the open openings embedded in the window (since, until] by similarity to the brief.

    Runs in the bound workspace, which drops known location and pay conflicts, its blocked employers, and the
    openings it already decided. Unknown workplace, eligibility, or pay never drops an opening. Returns at most MATCH_CANDIDATES IDs."""
    with index_ledger():
        brief_vector, = embed([brief_text(brief)], step="index_match")
    with db() as conn:
        rows = conn.execute(MATCH_SQL, {
            "model": embedding_model(), "since": since, "until": until, "limit": MATCH_CANDIDATES,
            "remote_only": allowed_work_arrangements(brief) == ["remote"], "residence": brief["residence"],
            "salary_minimum": brief["salary_minimum"], "pay_currency": brief["pay_currency"],
            "brief": "[" + ",".join(map(str, brief_vector)) + "]",
        }).fetchall()
    return [row["id"] for row in rows]


def screening_summary(result):
    """The visible outcome, or the exclusion and the criterion that decided it."""
    if not result or result.get("outcome") is None:
        return {"outcome": None}
    if result["outcome"] != "excluded" and result.get("location_scope") != "excluded":
        return {"outcome": result["outcome"]}
    criterion = result.get("screening_criterion") or (
        "location" if result.get("location_scope") == "excluded"
        else "pay" if result.get("pay_fit") == "below_minimum"
        else "primary_work" if result.get("primary_work") == "other"
        else "requirements" if result.get("requirements_fit") == "conflict" else "other")
    return {"outcome": "excluded", "criterion": criterion}


def _path_summary(runs, found, only, outcomes, screened, spend_usd, title_dropped=None):
    excluded = Counter(outcome["criterion"] for outcome in outcomes if outcome["outcome"] == "excluded")
    return {
        "found": found, "found_only": only,
        "screened_visible": sum(outcome["outcome"] in VISIBLE_OUTCOMES for outcome in outcomes),
        "title_triage_dropped_share": None if title_dropped is None else title_dropped / found if found else 0,
        "screened": screened,
        "excluded_share_by_criterion": {name: count / screened for name, count in sorted(excluded.items())}
        if screened else {},
        "usd_per_run": spend_usd / runs if runs else None,
    }


def shadow_report(days):
    """Compare the two paths over recent shadow matches in every workspace."""
    with db(control=True) as conn:
        records = conn.execute("""SELECT workspace_id,run_id,report FROM index_matches
                                  WHERE mode='shadow' AND created_at>=now()-%s""", (timedelta(days=days),)).fetchall()
        jobs = conn.execute("""
            SELECT j.workspace_id,j.id,a.result,a.run_id FROM index_matches m
            CROSS JOIN LATERAL jsonb_array_elements_text(m.report#>'{paths,discovery_jobs}') AS found(job_id)
            JOIN jobs j ON j.workspace_id=m.workspace_id AND j.id=found.job_id
            LEFT JOIN assessments a ON a.workspace_id=j.workspace_id AND a.version=j.current_version
            WHERE m.mode='shadow' AND m.created_at>=now()-%s""", (timedelta(days=days),)).fetchall()
    found = {(row["workspace_id"], row["id"]): row for row in jobs}
    discovery, match, discovery_screened = [], [], 0
    match_spend = discovery_spend = screening_spend = 0.0
    totals = Counter()
    for record in records:
        report, workspace = record["report"], record["workspace_id"]
        paths = report["paths"]
        for job_id in paths["discovery_jobs"]:
            job = found.get((workspace, job_id))
            discovery.append(screening_summary(job and job["result"]))
            discovery_screened += bool(job and job["run_id"] == record["run_id"] and job["result"])
        candidates = report["match"]["candidates"]
        match.extend(candidate for candidate in candidates if candidate["decision"] in ("screened", "in_workspace"))
        totals.update(discovery_found=len(paths["discovery_jobs"]), match_found=len(candidates),
                      discovery_only=len(paths["discovery_only"]["ranked_out"]) + len(paths["discovery_only"]["not_in_index"]),
                      not_in_index=len(paths["discovery_only"]["not_in_index"]), match_only=len(paths["match_only"]),
                      both=len(paths["both"]), match_screened=report["match"]["screened"],
                      title_dropped=sum(candidate["decision"] == "title_dropped" for candidate in candidates))
        discovery_spend += sum(report["discovery"]["spend_usd"].values())
        match_spend += sum(report["match"]["spend_usd"]["matching"].values())
        screening_spend += sum(report["match"]["spend_usd"]["screening"].values())
    # Discovery's assessments run outside the run, so they are charged at the dry run's cost per screening.
    per_screening = screening_spend / totals["match_screened"] if totals["match_screened"] else 0
    runs = len(records)
    return {
        "days": days, "runs": runs, "found_by_both": totals["both"],
        "discovery_openings_not_in_index": totals["not_in_index"],
        "discovery": _path_summary(runs, totals["discovery_found"], totals["discovery_only"], discovery,
                                   discovery_screened, discovery_spend + discovery_screened * per_screening),
        "match": _path_summary(runs, totals["match_found"], totals["match_only"], match, totals["match_screened"],
                               match_spend + screening_spend, totals["title_dropped"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("embed", help="Embed the open openings the current model has not embedded.")
    report = commands.add_parser("report", help="Compare discovery with index matches over recent shadow runs.")
    report.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    if args.command == "report":
        print(json.dumps(shadow_report(args.days), indent=2))
        return
    with measure_spend() as spend:
        count = embed_openings()
    print(f"Embedded {count} openings with {embedding_model()} for ${float(sum(spend.values())):.4f}.")


if __name__ == "__main__":
    main()
