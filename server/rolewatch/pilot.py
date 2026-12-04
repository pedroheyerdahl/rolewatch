"""Operator commands for the hosted Rolewatch pilot."""
import argparse

from .config import pilot_enabled
from .store import allow_workspace_email, migrate_hosted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Upgrade existing hosted workspace schemas")
    allow = commands.add_parser("allow", help="Approve an email in the Rolewatch database")
    allow.add_argument("email")
    args = parser.parse_args()

    if args.command == "migrate":
        if not pilot_enabled():
            parser.error("migrate requires ROLEWATCH_AUTH_MODE=workos")
        print(f"Upgraded {migrate_hosted()} workspace schemas")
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
