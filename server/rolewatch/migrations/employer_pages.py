"""Save the first-party pages an employer search found, once for every workspace."""
# A company's headquarters page does not depend on the posting, so one search serves every posting of the company for
# EMPLOYER_PAGES_DAYS. Like saved_facts, no grant is given to rolewatch_workspace: only control transactions use it.


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_index.employer_pages (
            page_key text PRIMARY KEY,
            pages jsonb NOT NULL,
            saved_at timestamptz NOT NULL DEFAULT now()
        )
    """)
