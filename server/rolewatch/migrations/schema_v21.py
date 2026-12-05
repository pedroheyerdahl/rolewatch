"""Group saved ads in review while retaining original postings and decisions."""


def populate_review_fingerprints(conn):
    from ..store import review_fingerprint

    updates = []
    for row in conn.execute("""SELECT id,posting FROM jobs WHERE duplicate_of IS NULL
                              AND posting->>'description' IS NOT NULL"""):
        if fingerprint := review_fingerprint(row["posting"]):
            updates.append((fingerprint, row["id"]))
    with conn.cursor() as cursor:
        cursor.executemany("UPDATE jobs SET review_fingerprint=%s WHERE id=%s", updates)


def migrate(conn):
    conn.execute("ALTER TABLE jobs ADD COLUMN review_fingerprint text")
    populate_review_fingerprints(conn)
    conn.execute("""CREATE INDEX jobs_review_fingerprint ON jobs(split_part(review_fingerprint,':',1))
                    WHERE review_fingerprint IS NOT NULL""")
