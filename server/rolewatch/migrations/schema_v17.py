"""Add Workable application aliases to existing web postings."""


def migrate(conn):
    from ..store import identity_keys, remember_identities

    for posting in conn.execute("""SELECT id,company,title,posting->>'key' AS key,
                                          posting->>'application_url' AS application_url
                                   FROM jobs WHERE duplicate_of IS NULL AND posting->>'key' LIKE 'web:%'
                                     AND posting->>'application_url' ILIKE 'https://apply.workable.com/j/%'"""):
        keys = identity_keys(posting)
        if keys:
            remember_identities(conn, posting["id"], keys)
