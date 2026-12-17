"""Rolewatch database migration, invitation, and dedup recheck commands."""
import argparse
import json
from uuid import UUID

from .auth import local_workspace_id
from . import index_dedup, index_store
from .config import INDEX_WORKSPACE_ID
from .store import allow_workspace_email, bind_workspace, db, migrate


def recheck_merges(apply):
    """Reverse the past dedup merges today's rules would not make: a board that lists both now, places that disagree
    or stated work modes that conflict, and, when the model also calls the pair different, openings of two roles or descriptions that share
    too little text. Each reversal is saved as a dedup decision, so the next crawl leaves the pair apart. Without
    --apply, the change is rolled back after the report; the model is asked either way."""
    reversed_count, examples, kept, verdicts = 0, [], set(), {}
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
                merged, survivor = (index_dedup.comparable(merge[side]["posting"], index_dedup.board_facts(merge[side]),
                                                           merge[f"{side}_sources"]) for side in ("merged", "survivor"))
                if index_dedup.candidate(merged, survivor):
                    scores = index_dedup.similarity(merged, survivor)
                    if index_dedup.similarity_verdict(scores) != "different":
                        kept.add(pair)
                        continue
                    evidence = {"method": "recheck", **scores}
                else:
                    evidence = {"method": "recheck_candidate"}
                # Titles and text are worded many ways for one job, so a pair only they tell apart is reversed only
                # when the model also calls it different. A board listing both now, places and work modes are facts and need
                # no model.
                # A reversal elsewhere on the survivor brings this pair back unchanged, so its verdict is reused.
                if index_dedup.facts_agree(merged, survivor):
                    asked = (pair, *(side[field] for side in (merged, survivor) for field in ("title", "description")))
                    if asked not in verdicts:
                        verdicts[asked] = index_dedup.model_verdict(merged, survivor)
                    if verdicts[asked] != "different":
                        kept.add(pair)
                        continue
                    evidence["model"] = "different"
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
    recheck = commands.add_parser("recheck-merges",
                                  help="Count, or with --apply reverse, past dedup merges today's rules would not make")
    recheck.add_argument("--apply", action="store_true")
    replay = commands.add_parser("replay-paused-screening", help="Try a bounded set of billing-paused checks without paid calls")
    replay.add_argument("--limit", type=int, default=1000)
    replay.add_argument("--after", metavar="CURSOR", help="Continue after the previous page's next_cursor")
    args = parser.parse_args()

    if args.command == "migrate":
        print(f"Applied {migrate(provision_local=local_workspace_id() is not None)} database migrations")
    elif args.command == "recheck-merges":
        recheck_merges(args.apply)
    elif args.command == "replay-paused-screening":
        if args.limit < 1:
            replay.error("--limit must be positive")
        after = None
        if args.after is not None:
            workspace, _, version = args.after.partition("/")
            try:
                after = (UUID(workspace), version)
                if len(version) != 64 or any(char not in "0123456789abcdef" for char in version):
                    raise ValueError
            except ValueError:
                replay.error("--after must be a next_cursor returned by an earlier page")
        from .store import bind_connection_pool, connection_pool
        from .worker import replay_paused_screening
        with connection_pool(max_size=2) as pool, bind_connection_pool(pool):
            print(json.dumps(replay_paused_screening(args.limit, after=after), sort_keys=True))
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
