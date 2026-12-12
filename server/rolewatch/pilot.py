"""Rolewatch database migration, invitation, and one-time backfill commands."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal

from .api import INBOX_FILTER, REVIEW_AD_JOIN
from .auth import local_workspace_id
from .boards import ats_identity_key, posting_key, url_identity_key
from . import index_dedup, index_store
from .config import INDEX_WORKSPACE_ID
from .index_store import WORKSPACE_OPENINGS, _write_board_facts
from .index_version import read_board_facts
from .queues import (AUTOMATED, AWAITING_DECISION, CANONICAL_JOB, INBOX_CANDIDATE, INDEX_TRACKED, JOBS,
                     LOCATION_SCOPE, NOT_BLOCKED, OPEN, POSTING_CLOSED)
from .screening_runs import mark_inbox_changed, rescreen_postings
from .store import (APPLICATION_STAGES, APPLIED_STATUSES, POLICY, allow_workspace_email, bind_workspace, db,
                    migrate, profile_data, remember_identities)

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
                # A new assessment under the current policy, with the saved result in effect until it finishes.
                count = rescreen_postings(conn, profile_data(conn, lock=True), [job["posting"] for job in jobs],
                                          reuse=False)
                mark_inbox_changed(conn)
        if jobs:
            print(f"{workspace}: {count} jobs" + (" queued" if apply else ""))
        total += count
    estimate = (f"about ${Decimal(total * CALLS_PER_JOB) * per_call:.2f} at the last {USAGE_DAYS} days' "
                f"OpenAI cost per call" if per_call is not None else "no recent OpenAI usage to price it")
    print(f"{total} jobs in {len(workspaces)} workspaces, {estimate}."
          + ("" if apply else " Pass --apply to queue them."))


# Open-state sightings on boards nobody watches and on web pages. Per-user discovery reread them, and nothing does
# after the cutover to the index.
RETIRED_SOURCE = """NOT EXISTS (
    SELECT FROM sources w WHERE (w.workspace_id,w.id)=(s.workspace_id,s.source_id) AND w.watched)"""
UNTRACKED_SIGHTING = f"s.on_board AND {RETIRED_SOURCE}"
HANDOVER_EXAMPLES = 3


def remember_replacement_requisitions(conn):
    """Copy the requisitions discovery verified for each application, closed ones too, into its identity keys.

    Discovery history was the only record of some replacement requisitions, and it is no longer read."""
    keys = defaultdict(set)
    for lead in conn.execute("""
            SELECT a.id AS job_id, l.url, l.board, l.requisition FROM discovery_leads l JOIN jobs j ON j.id=l.job_id
            JOIN jobs a ON a.id=COALESCE(j.duplicate_of, j.id)  -- a merged copy's leads belong to its application
            WHERE a.status=ANY(%s) AND a.duplicate_of IS NULL AND l.state IN ('verified','known')
              AND l.board IS NOT NULL AND l.requisition IS NOT NULL""", (list(APPLIED_STATUSES),)):
        # A lead's requisition may be a routing ID cut for Workday; its job URL keeps the exact one.
        keys[lead["job_id"]].add(url_identity_key(lead["url"]) or ats_identity_key(
            posting_key(lead["board"]["kind"], lead["board"]["url"], lead["requisition"])))
    for job_id, job_keys in keys.items():
        remember_identities(conn, job_id, sorted(job_keys))


def hand_over_postings(apply):
    """Give the index the posting state of jobs only per-user discovery kept, and report what that changes.

    An application, or a job only discovery kept open, that the index holds (by its posting key, or else as the one
    opening sharing its identity keys) is linked to that opening, so the crawl decides when it closes. A sighting nothing rereads stops counting as open. Without --apply, the change is rolled back after the report."""
    # Blocked workspaces too: the command only corrects saved data, and their sightings would outlive an unblock.
    with db(control=True) as conn:
        workspaces = [row["id"] for row in conn.execute("SELECT id FROM rolewatch_control.workspaces ORDER BY id")]
    totals = Counter(dict.fromkeys(
        ("stay", "closed_in_index", "not_linked", "applications_closed", "applications_reopened"), 0))
    examples = {reason: [] for reason in totals if reason != "stay"}
    for workspace in workspaces:
        with bind_workspace(workspace), db() as conn, conn.transaction(force_rollback=not apply):
            remember_replacement_requisitions(conn)
            jobs = conn.execute(f"""
                WITH workspace_jobs AS (
                    SELECT j.workspace_id, j.id, j.identity_keys, j.posting->>'key' AS posting_key,
                           ({INBOX_FILTER}) AS shown
                    {JOBS} {REVIEW_AD_JOIN} WHERE {CANONICAL_JOB} AND ((NOT {INDEX_TRACKED} AND j.status=ANY(%(stages)s)) OR EXISTS (
                        SELECT FROM job_sources s WHERE (s.workspace_id,s.job_id)=(j.workspace_id,j.id) AND {UNTRACKED_SIGHTING}))
                )
                SELECT j.id, j.shown, m.opening_id, {INDEX_TRACKED} AS linked FROM workspace_jobs j
                LEFT JOIN ({WORKSPACE_OPENINGS}) m ON (m.workspace_id,m.job_id)=(j.workspace_id,j.id)""",
                {"stages": list(APPLICATION_STAGES)}).fetchall()
            # The report counts applications whose Closed label the hand-over adds or removes.
            closed_before = {row["id"] for row in conn.execute(
                f"SELECT j.id FROM jobs j WHERE j.id=ANY(%s) AND j.status=ANY(%s) AND {POSTING_CLOSED}",
                ([job["id"] for job in jobs], list(APPLICATION_STAGES)))}
            conn.cursor().executemany(
                "INSERT INTO index_job_openings(job_id,opening_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                # A job a run already linked keeps its link.
                [(job["id"], job["opening_id"]) for job in jobs if job["opening_id"] is not None and not job["linked"]])
            # Nothing rereads a retired source, so its last check no longer says the page is there. A check that found
            # the page gone stays true, and keeps the label the previous release shows after a rollback.
            conn.execute(f"""UPDATE job_sources s SET on_board=false, last_check_present=NULLIF(s.last_check_present,true)
                             WHERE {RETIRED_SOURCE} AND (s.on_board OR s.last_check_present)""")
            shown = {job["id"] for job in jobs if job["shown"]}
            counts = Counter()
            for job in conn.execute(f"""
                SELECT j.id, j.title, j.company, {AWAITING_DECISION} AS awaiting,
                       {INBOX_CANDIDATE} AS inbox, j.status=ANY(%s) AS applied, {INDEX_TRACKED} AS tracked,
                       {POSTING_CLOSED} AS closed
                FROM jobs j WHERE j.id=ANY(%s) ORDER BY j.id""", (list(APPLICATION_STAGES), [job["id"] for job in jobs])):
                if job["applied"]:
                    was_closed = job["id"] in closed_before
                    reason = (None if job["closed"] == was_closed
                              else "applications_closed" if job["closed"] else "applications_reopened")
                elif job["awaiting"] and job["id"] in shown:
                    reason = "stay" if job["inbox"] else "closed_in_index" if job["tracked"] else "not_linked"
                else:
                    reason = None
                if reason:
                    counts[reason] += 1
                    if reason != "stay" and len(examples[reason]) < HANDOVER_EXAMPLES:
                        examples[reason].append(f"{job['title']} at {job['company']} ({workspace})")
            if apply:
                mark_inbox_changed(conn)
            if jobs:
                print(f"{workspace}: {len(jobs)} jobs" + (" handed over" if apply else "") + "; "
                      + ", ".join(f"{reason.replace('_', ' ')} {counts[reason]}" for reason in totals))
            totals.update(counts)
    print(f"Inbox jobs that stay: {totals['stay']}. Leave the inbox, closed in the index: "
          f"{totals['closed_in_index']}; not linked to one index opening: {totals['not_linked']}. "
          f"Applications shown as closed: {totals['applications_closed']}; no longer closed: "
          f"{totals['applications_reopened']}.")
    for reason, titles in examples.items():
        if titles:
            print(f"Examples, {reason.replace('_', ' ')}: {'; '.join(titles)}")
    if not apply:
        print("Nothing changed. Pass --apply to hand them over.")


WATCHED_HANDOVER = """
    WITH RECURSIVE watched AS MATERIALIZED (
        SELECT j.workspace_id,j.id,j.posting->>'key' AS key,j.identity_keys,w.kind,w.url
        FROM sources w JOIN job_sources s ON (w.workspace_id,w.id)=(s.workspace_id,s.source_id)
        JOIN jobs j ON (j.workspace_id,j.id)=(s.workspace_id,s.job_id)
        WHERE w.watched AND s.on_board AND j.duplicate_of IS NULL
    ), evidence AS MATERIALIZED (
        SELECT w.*, p.opening_id,
            CASE
                WHEN i.id IS NULL THEN 'no active public source'
                WHEN p.opening_id IS NULL THEN 'no exact posting'
                WHEN NOT p.present OR o.state<>'open' OR o.merged_into IS NOT NULL THEN 'posting not open'
                WHEN p.feed_missing_since IS NOT NULL THEN 'posting awaiting source check'
                WHEN ('ats:' || lower(w.key))=ANY(w.identity_keys)
                 AND ('ats:' || lower(w.key))=ANY(o.identity_keys) THEN NULL
                ELSE 'native identity missing'
            END AS issue
        FROM watched w LEFT JOIN rolewatch_index.sources i
            ON i.url=w.url AND i.kind=w.kind AND i.state='active' AND NOT i.aggregator
        LEFT JOIN rolewatch_index.posting_presence p ON p.source_id=i.id AND p.posting_key=w.key
        LEFT JOIN rolewatch_index.openings o ON o.id=p.opening_id
    ), candidates AS MATERIALIZED (
        SELECT workspace_id,id,key,min(opening_id) AS opening_id,
            CASE WHEN count(DISTINCT opening_id)>1 THEN 'multiple index owners' ELSE min(issue) END AS issue
        FROM evidence GROUP BY workspace_id,id,key
    ), lineage AS (
        SELECT DISTINCT workspace_id,opening_id AS target,opening_id FROM candidates WHERE issue IS NULL
        UNION ALL
        SELECT l.workspace_id,l.target,o.id FROM lineage l
        JOIN rolewatch_index.openings o ON o.merged_into=l.opening_id AND o.state='merged'
    ), workspace_jobs AS MATERIALIZED (
        SELECT j.workspace_id,j.id,j.posting->>'key' AS key,j.identity_keys
        FROM jobs j JOIN (SELECT DISTINCT workspace_id FROM watched) w USING (workspace_id)
        WHERE j.duplicate_of IS NULL
    ), linked_owners AS MATERIALIZED (
        SELECT l.workspace_id,l.target,x.job_id
        FROM index_job_openings x JOIN lineage l
          ON (x.workspace_id,x.opening_id)=(l.workspace_id,l.opening_id)
    )
    SELECT c.workspace_id,c.id,c.key,c.opening_id,
        CASE
            WHEN c.issue IS NOT NULL THEN c.issue
            WHEN EXISTS (SELECT FROM rolewatch_index.posting_presence p
                         WHERE p.posting_key=c.key AND p.opening_id<>c.opening_id) THEN 'multiple index owners'
            WHEN EXISTS (SELECT FROM index_job_openings x
                         WHERE (x.workspace_id,x.job_id)=(c.workspace_id,c.id)
                           AND x.opening_id<>c.opening_id) THEN 'existing link requires review'
            WHEN EXISTS (
                SELECT FROM workspace_jobs j
                WHERE j.workspace_id=c.workspace_id AND j.id<>c.id
                AND (j.key=c.key OR j.identity_keys && o.identity_keys OR EXISTS (
                    SELECT FROM linked_owners l
                    WHERE (l.workspace_id,l.target,l.job_id)=(c.workspace_id,c.opening_id,j.id)
                ))
            ) THEN 'other workspace job claims opening'
            WHEN EXISTS (SELECT FROM index_job_openings x WHERE (x.workspace_id,x.job_id)=(c.workspace_id,c.id))
                THEN 'already linked'
            ELSE 'ready'
        END AS reason
    FROM candidates c LEFT JOIN rolewatch_index.openings o ON o.id=c.opening_id
    ORDER BY c.workspace_id,c.id
"""


def hand_over_watched_postings(apply):
    """Link existing watched sightings without changing a workspace job or its last observed state."""
    with db(control=True, read_snapshot=not apply) as conn:
        if apply:
            # Ownership and unwatch must stay put between checking the evidence and committing the links.
            conn.execute("""LOCK TABLE sources,job_sources,jobs,rolewatch_index.sources,
                            rolewatch_index.posting_presence,rolewatch_index.openings,index_job_openings
                            IN SHARE ROW EXCLUSIVE MODE NOWAIT""")
        rows = conn.execute(WATCHED_HANDOVER).fetchall()
        if apply:
            conn.cursor().executemany(
                "INSERT INTO index_job_openings(workspace_id,job_id,opening_id) VALUES (%s,%s,%s)",
                [(r["workspace_id"], r["id"], r["opening_id"]) for r in rows if r["reason"] == "ready"],
            )
    counts = Counter(row["reason"] for row in rows)
    ready = counts.pop("ready", 0)
    print(f"{len(rows)} watched jobs. {ready} {'linked' if apply else 'ready to link'}.")
    for reason, count in sorted(counts.items()):
        print(f"{count} {reason}")
        if reason != "already linked":
            for row in (r for r in rows if r["reason"] == reason):
                print(f"  {row['workspace_id']}/{row['id']} {row['key']} (index opening {row['opening_id']})")
    if not apply:
        print("Nothing changed.")


def fill_board_facts(apply):
    """Parse board facts from the saved posting of each open current version that has none: the versions the
    idx-4f rekey (migration 35) left unread. Their saved postings are the full detail reads a fresh fetch would
    give the same version (same raw fields as versions read since), so a parse settles them now instead of at their
    next detail refresh. Without --apply, only counts them."""
    # One scan finds them; each batch then reads its postings by key, so the run never rescans the versions table.
    with db(control=True) as conn:
        openings = [row["id"] for row in conn.execute("""
            SELECT o.id FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
            WHERE o.state='open' AND v.board_facts_revision IS NULL ORDER BY o.id""")]
    if not apply:
        print(f"Open versions without board facts: {len(openings)}. Nothing changed. Pass --apply to fill them.")
        return
    filled = 0
    for start in range(0, len(openings), 1000):
        with db(control=True) as conn:
            rows = conn.execute("""
                SELECT o.id AS opening_id,o.current_version AS version,v.posting,s.kind
                FROM rolewatch_index.openings o
                JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                JOIN rolewatch_index.sources s ON s.id=v.source_id
                WHERE o.id=ANY(%s) AND o.state='open' AND v.board_facts_revision IS NULL""",
                (openings[start:start + 1000],)).fetchall()
            if rows:
                filled += len(_write_board_facts(conn, {
                    (row["opening_id"], row["version"]): read_board_facts(row["kind"], row["posting"]) for row in rows
                }, first_read=True))
    print(f"Open versions without board facts: {len(openings)}. Filled: {filled}.")


def recheck_merges(apply):
    """Reverse the past dedup merges today's rules would not make: openings of two roles, places that disagree,
    stated work modes that conflict, or descriptions that share too little text. Each reversal is saved as a dedup
    decision, so the next crawl leaves the pair apart. Without --apply, the change is rolled back after the report."""
    reversed_count, examples, kept = 0, [], set()
    with (bind_workspace(INDEX_WORKSPACE_ID), db(control=True) as conn,
          conn.transaction(force_rollback=not apply)):
        # A reversal moves a posting off its survivor, so the survivor's other merges are compared again against the
        # postings it still holds; look again until no merge is left unchecked.
        while merges := [merge for merge in index_store.dedup_merges(conn)
                         if (merge["opening_id"], merge["into_id"]) not in kept]:
            changed = set()
            for merge in merges:
                pair = (merge["opening_id"], merge["into_id"])
                if merge["into_id"] in changed:
                    continue
                if not merge["merged"] or not merge["survivor"]:
                    kept.add(pair)
                    continue
                merged, survivor = (index_dedup.comparable(side["posting"], index_dedup.board_facts(side))
                                    for side in (merge["merged"], merge["survivor"]))
                if index_dedup.candidate(merged, survivor):
                    scores = index_dedup.similarity(merged, survivor)
                    if index_dedup.similarity_verdict(scores) != "different":
                        kept.add(pair)
                        continue
                    evidence = {"method": "recheck", **scores}
                else:
                    evidence = {"method": "recheck_candidate"}
                index_store.unmerge_opening(conn, merge["opening_id"])
                index_store.record_dedup_decisions(conn, merge["opening_id"], [(merge["into_id"], "different", evidence)])
                reversed_count += 1
                changed.add(merge["into_id"])
                kept = {other for other in kept if other[1] != merge["into_id"]}
                if len(examples) < 20:
                    examples.append((merge["method"], merged["title"], merged["location"], survivor["title"],
                                     survivor["location"]))
        totals = {"kept": len(kept), "reversed": reversed_count}
    print(totals)
    for example in examples:
        print(" | ".join(example))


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
    handover = commands.add_parser("hand-over-postings",
                                   help="Report, or with --apply make, the index the owner of discovery jobs' posting state")
    handover.add_argument("--apply", action="store_true")
    handover.add_argument("--watched", action="store_true",
                          help="Link exact open watched postings for the shared collection cutover")
    fill = commands.add_parser("fill-board-facts",
                               help="Count, or with --apply fill, open versions' board facts from their saved postings")
    fill.add_argument("--apply", action="store_true")
    recheck = commands.add_parser("recheck-merges",
                                  help="Count, or with --apply reverse, past dedup merges today's rules would not make")
    recheck.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    if args.command == "migrate":
        print(f"Applied {migrate(provision_local=local_workspace_id() is not None)} database migrations")
    elif args.command == "rescreen-old-policy":
        rescreen_old_policy(args.apply)
    elif args.command == "hand-over-postings":
        (hand_over_watched_postings if args.watched else hand_over_postings)(args.apply)
    elif args.command == "fill-board-facts":
        fill_board_facts(args.apply)
    elif args.command == "recheck-merges":
        recheck_merges(args.apply)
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
