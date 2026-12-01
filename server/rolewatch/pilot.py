"""Operator commands for the invite-only Rolewatch pilot."""
import argparse

from .store import adopt_legacy_workspace, allow_workspace_email


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    allow = commands.add_parser("allow", help="Approve an email in the Rolewatch database")
    allow.add_argument("email")
    adopt = commands.add_parser("adopt-owner", help="Move a restored legacy database into the owner's workspace")
    adopt.add_argument("--expect-database", required=True, help="Exact name of the restored copy")
    adopt.add_argument("--subject", required=True, help="Immutable WorkOS user ID")
    args = parser.parse_args()

    if args.command == "allow":
        allow_workspace_email(args.email)
        print("Email approved for the pilot.")
    else:
        print(adopt_legacy_workspace(args.subject, expected_database=args.expect_database))


if __name__ == "__main__":
    main()
