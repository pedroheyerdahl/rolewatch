"""Operator commands for the invite-only Rolewatch pilot."""
import argparse

from .auth import pilot_enabled
from .store import adopt_legacy_workspace, allow_workspace_email, migrate_hosted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Upgrade existing hosted workspace schemas")
    allow = commands.add_parser("allow", help="Approve an email in the Rolewatch database")
    allow.add_argument("email")
    adopt = commands.add_parser("adopt-owner", help="Move a restored legacy database into the owner's workspace")
    adopt.add_argument("--expect-database", required=True, help="Exact name of the restored copy")
    adopt.add_argument("--subject", required=True, help="Immutable WorkOS user ID")
    args = parser.parse_args()

    if args.command == "migrate":
        if not pilot_enabled():
            parser.error("migrate requires ROLEWATCH_AUTH_MODE=workos")
        print(f"Upgraded {migrate_hosted()} workspace schemas")
    elif args.command == "allow":
        allow_workspace_email(args.email)
        print("Email approved for the pilot.")
    else:
        print(adopt_legacy_workspace(args.subject, expected_database=args.expect_database))


if __name__ == "__main__":
    main()
