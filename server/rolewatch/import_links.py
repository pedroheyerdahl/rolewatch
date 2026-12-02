"""Queue exact employer posting URLs without running a broad search."""
import argparse

from .discovery_leads import enqueue_link_run
from .store import db


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("urls", nargs="+", metavar="URL")
    args = parser.parse_args()
    try:
        with db() as conn:
            run_id = enqueue_link_run(conn, args.urls)
    except ValueError as exc:
        parser.error(str(exc))
    print(run_id)


if __name__ == "__main__":
    main()
