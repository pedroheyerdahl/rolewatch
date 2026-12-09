"""Split the openings that cut-short Workday URL IDs had collapsed. A Workday posting is now identified by its native
requisition, and its URL adds only the ID as the URL writes it, so no new collapse can form."""


def migrate(conn, _version):
    from ..index_store import split_collapsed_openings  # The index writer imports the store, which runs migrations.

    split_collapsed_openings(conn, "workday")
