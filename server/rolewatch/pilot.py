"""Rolewatch database migration and invitation commands."""
import argparse

from .auth import local_workspace_id
from .store import allow_workspace_email, migrate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Prepare the Rolewatch database and upgrade workspace schemas")
    allow = commands.add_parser("allow", help="Approve an email in the Rolewatch database")
    allow.add_argument("email")
    args = parser.parse_args()

    if args.command == "migrate":
        print(f"Upgraded {migrate(provision_local=local_workspace_id() is not None)} workspace schemas")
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
