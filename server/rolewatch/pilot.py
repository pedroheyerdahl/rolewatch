"""Rolewatch database migration and invitation commands."""
import argparse

from .auth import local_workspace_id
from .index_store import seed_from_workspaces
from .store import allow_workspace_email, migrate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Prepare or upgrade the Rolewatch database")
    allow = commands.add_parser("allow", help="Approve an email in the Rolewatch database")
    allow.add_argument("email")
    commands.add_parser("seed-index", help="Register every board workspaces know in the shared job index")
    args = parser.parse_args()

    if args.command == "migrate":
        print(f"Applied {migrate(provision_local=local_workspace_id() is not None)} database migrations")
    elif args.command == "seed-index":
        seeded = seed_from_workspaces()
        print(f"Registered {seeded['registered']} new index sources from {seeded['boards']} workspace boards. "
              f"Skipped {seeded['invalid']} invalid boards. "
              f"{seeded['unresolved_links']} board links are known only from job rows and were not read.")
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
