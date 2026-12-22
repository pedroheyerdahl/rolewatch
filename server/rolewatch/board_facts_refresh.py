"""Read the index's board facts again after a reader change. The worker runs it as a process of its own."""
from . import stops
from .index_store import refresh_board_facts
from .store import bind_connection_pool, connection_pool
from .telemetry import event


def main():
    # One connection, which the worker's waiting job leaves free (worker.worker_pool_size).
    with connection_pool(max_size=1) as pool, bind_connection_pool(pool), stops.recording():
        read, changed = refresh_board_facts()
        event("index_board_facts_refreshed", seen=read, changed=changed)


if __name__ == "__main__":
    main()
