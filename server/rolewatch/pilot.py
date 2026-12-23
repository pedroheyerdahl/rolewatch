"""Rolewatch database migration command."""
import argparse

from .auth import local_workspace_id
from .migrations import migrate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Prepare or upgrade the Rolewatch database")
    parser.parse_args()
    print(f"Applied {migrate(provision_local=local_workspace_id() is not None)} database migrations")


if __name__ == "__main__":
    main()
