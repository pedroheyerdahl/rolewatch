"""Move existing workspace data to the current settings and identity formats."""
from pathlib import Path


def migrate(conn):
    from .store import identity_keys, remember_identities

    conn.execute(Path(__file__).with_suffix(".sql").read_text())
    for posting in conn.execute("""SELECT id,url,company,title,identity_keys,posting->>'key' AS key,
                                          posting->>'application_url' AS application_url
                                   FROM jobs WHERE duplicate_of IS NULL AND posting->>'key' IS NOT NULL
                                     AND NOT (posting @> '{"raw":{"demo":true}}')"""):
        saved_keys = posting.pop("identity_keys") or []
        missing = [key for key in identity_keys(posting) if key.startswith("uuid:") and key not in saved_keys]
        if missing:
            remember_identities(conn, posting["id"], missing)
