"""Rolewatch database migration, invitation, and one-time backfill commands."""
import argparse
from decimal import Decimal

from .auth import local_workspace_id
from .queues import AUTOMATED, CANONICAL_JOB, LOCATION_SCOPE, NOT_BLOCKED, OPEN
from .screening_runs import finish_rescreen, mark_inbox_changed
from .store import POLICY, allow_workspace_email, bind_workspace, db, enqueue_run, migrate, profile_data, version_posting

# Open jobs that automatic screening, under an earlier policy, showed in the inbox or excluded on a rule that has since
# changed: on location, by the old route or the funnel, on what employer research read, or on a skill the user lacks,
# which screening now only flags. The old route's eligibility stage excluded on location by any of its settings.
OLD_RESULTS = f"""
    FROM jobs j JOIN assessments a ON a.version=j.current_version
    WHERE {CANONICAL_JOB} AND {OPEN} AND {NOT_BLOCKED} AND {AUTOMATED} AND a.state='complete'
      AND a.input->>'policy' IS DISTINCT FROM %(policy)s
      AND (({LOCATION_SCOPE} IS DISTINCT FROM 'excluded' AND a.result->>'outcome' IN ('strong','plausible','needs_review'))
           OR {LOCATION_SCOPE}='excluded'
           OR (a.result->>'screening_stage' IN ('eligibility','research_facts') AND a.result->>'outcome'='excluded')
           OR (a.result->>'outcome'='excluded' AND (a.result->'preference_conflict'->>'kind'='missing_skill'
                                                    OR a.result->>'screening_criterion'='missing_skills')))"""
# A job that passes `check` usually reads its application form and description and runs the fit step. Research and
# confirmations add calls on a few jobs, so the preview is an estimate, not a bound.
CALLS_PER_JOB = 3
USAGE_DAYS = 14


def rescreen_old_policy(apply):
    with db(control=True) as conn:
        workspaces = [row["id"] for row in conn.execute(
            "SELECT id FROM rolewatch_control.workspaces WHERE blocked_at IS NULL ORDER BY id")]
        usage = conn.execute("""SELECT sum(estimated_dollars) AS dollars, sum(calls) AS calls
                                FROM rolewatch_control.provider_usage
                                WHERE provider='openai' AND day > current_date - %s""", (USAGE_DAYS,)).fetchone()
    per_call = usage["dollars"] / usage["calls"] if usage["calls"] and usage["dollars"] is not None else None
    total = 0
    for workspace in workspaces:
        with bind_workspace(workspace), db() as conn:
            jobs = conn.execute(f"SELECT j.posting {OLD_RESULTS} ORDER BY j.id", {"policy": POLICY}).fetchall()
            count = len(jobs)
            if jobs and apply:
                profile = profile_data(conn, lock=True)
                run_id = enqueue_run(conn, "rescreen")
                conn.execute("UPDATE runs SET collection_started_at=now() WHERE id=%s", (run_id,))
                # A new assessment under the current policy, with the saved result in effect until it finishes.
                count = sum(version_posting(conn, job["posting"], profile, run_id, reuse=False) for job in jobs)
                finish_rescreen(conn, run_id, len(jobs))
                mark_inbox_changed(conn)
        if jobs:
            print(f"{workspace}: {count} jobs" + (" queued" if apply else ""))
        total += count
    estimate = (f"about ${Decimal(total * CALLS_PER_JOB) * per_call:.2f} at the last {USAGE_DAYS} days' "
                f"OpenAI cost per call" if per_call is not None else "no recent OpenAI usage to price it")
    print(f"{total} jobs in {len(workspaces)} workspaces, {estimate}."
          + ("" if apply else " Pass --apply to queue them."))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Prepare or upgrade the Rolewatch database")
    allow = commands.add_parser("allow", help="Approve an email in the Rolewatch database")
    allow.add_argument("email")
    rescreen = commands.add_parser("rescreen-old-policy",
                                   help="Count, or with --apply queue, open jobs shown, or excluded on location, employer "
                                        "research, or a missing skill, under an earlier policy")
    rescreen.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    if args.command == "migrate":
        print(f"Applied {migrate(provision_local=local_workspace_id() is not None)} database migrations")
    elif args.command == "rescreen-old-policy":
        rescreen_old_policy(args.apply)
    else:
        invitation = allow_workspace_email(args.email)
        print({
            "ready": "Email approved for the pilot.",
            "waiting_for_capacity": "Email approved. The pilot is currently full.",
            "already_joined": "This account already has a workspace.",
            "already_used": "An invitation for this email has already been used.",
            "blocked": "This workspace is blocked. Restore access in Admin.",
        }[invitation["status"]])


if __name__ == "__main__":
    main()
