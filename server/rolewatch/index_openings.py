"""One opening per job across boards: its identity keys, merges, and the pairs dedup compares."""
from datetime import datetime, UTC

from psycopg.types.json import Jsonb

from .boards import FEEDS, ats_identity_key
from . import employer_names, index_text
from .job_store import identity_keys, keep_one_job, revise_inboxes

# Older openings of one employer and role that dedup compares a new opening with, the closest places first.
DEDUP_PAIRS_PER_OPENING = 20
DEDUP_RECENT_OPENINGS = 200
# When a posting was last seen, from its row `p` and its source `s`. A complete read that finds everything the source
# lists dates them all at once (sources.seen_through), so their own last_seen stays behind until one changes or closes.
LAST_SEEN = "CASE WHEN p.present THEN GREATEST(p.last_seen,s.seen_through) ELSE p.last_seen END"
# Whether one board lists or once listed both a newer opening `n` and an older one `o`. They are two roles then, also
# after one of them closes. An older one no read has found since the newer one appeared was replaced by it.
_LISTED_TOGETHER = f"""EXISTS (SELECT FROM rolewatch_index.posting_presence a
    JOIN rolewatch_index.posting_presence p ON p.source_id=a.source_id
    JOIN rolewatch_index.sources s ON s.id=p.source_id
    WHERE a.opening_id=n.id AND p.opening_id=o.id
    AND (a.present AND p.present OR {LAST_SEEN}>=n.first_seen))"""


def published_time(raw):
    # The same fields as jobs.posting_published.
    value = raw.get("publishedAt") or raw.get("first_published")
    try:
        published = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return published if published.tzinfo else published.replace(tzinfo=UTC)


def page_identity_keys(posting, url):
    """Keys for the exact published page, without aliases from forms or identifiers shared across sites."""
    if not url:
        return []
    return [key for key in identity_keys({"url": url, "title": posting["title"], "company": posting["company"]})
            if key.startswith(("url:", "ats:"))]


def posting_identity_keys(posting):
    """A posting's identity keys. A feed ad also carries its employer link's page keys, prefixed so they match only
    the publisher of that page (see _linked_opening), never as an alias of other postings."""
    keys = {*identity_keys(posting), ats_identity_key(posting["key"])}
    if posting["key"].partition(":")[0] in FEEDS:
        keys.update("feed-lead:" + key for key in page_identity_keys(posting, posting.get("application_url")))
    return keys


def _move_versions(conn, opening_id, into_id, presence):
    """Move the versions these postings show or saved earlier to another opening. Returns the versions' postings."""
    shown = {row["version_id"] for row in presence}
    listed = {(row["source_id"], row["posting_key"]) for row in presence}
    moved = {row["id"]: row["posting"] for row in index_text.describe(conn, conn.execute(
                 "SELECT id,source_id,posting FROM rolewatch_index.posting_versions WHERE opening_id=%s", (opening_id,)))
             if row["id"] in shown or (row["source_id"], row["posting"]["key"]) in listed}
    conn.execute("UPDATE rolewatch_index.posting_versions SET opening_id=%s WHERE id=ANY(%s)", (into_id, list(moved)))
    return list(moved.values())


def merge_repeat(conn, opening_id, into_id, method, evidence):
    """Merge an opening dedup found to repeat an older one, unless a board has listed both at once: dedup runs
    beside the crawls. Returns whether it merged."""
    conn.execute("SELECT 1 FROM rolewatch_index.openings WHERE id IN (%s,%s) ORDER BY id FOR UPDATE",
                 (opening_id, into_id))
    if conn.execute(f"""SELECT {_LISTED_TOGETHER} AS shared
                        FROM rolewatch_index.openings n, rolewatch_index.openings o WHERE n.id=%(new)s AND o.id=%(old)s""",
                    {"new": opening_id, "old": into_id}).fetchone()["shared"]:
        return False
    return merge_openings(conn, opening_id, into_id, method, evidence)


def merge_openings(conn, opening_id, into_id, method, evidence, *, revisions=None):
    """Move a newer opening's postings, sources, identity keys and workspace jobs to an older opening. Returns whether
    it merged."""
    rows = conn.execute("""SELECT id,state,identity_keys FROM rolewatch_index.openings
                           WHERE id IN (%s,%s) ORDER BY id FOR UPDATE""", (opening_id, into_id)).fetchall()
    if len(rows) != 2 or opening_id <= into_id or any(row["state"] == "merged" for row in rows):
        return False
    into, opening = rows
    listed = conn.execute("""SELECT source_id,posting_key,version_id FROM rolewatch_index.posting_presence
                             WHERE opening_id=%s""", (opening_id,)).fetchall()
    posting_keys = sorted({row["posting_key"] for row in listed})
    # A repost can carry a version the older opening already holds. Its postings then show that one.
    conn.execute("""
        WITH repeated AS (
            SELECT n.id,o.id AS held FROM rolewatch_index.posting_versions n
            JOIN rolewatch_index.posting_versions o ON (o.version,o.opening_id)=(n.version,%(into)s)
            WHERE n.opening_id=%(opening)s
        ), shown AS (
            UPDATE rolewatch_index.posting_presence p SET version_id=r.held FROM repeated r
            WHERE p.opening_id=%(opening)s AND p.version_id=r.id
        )
        DELETE FROM rolewatch_index.posting_versions v USING repeated r WHERE v.id=r.id
    """, {"into": into_id, "opening": opening_id})
    # A version of a posting that has since moved to another opening stays behind.
    _move_versions(conn, opening_id, into_id, listed)
    conn.execute("UPDATE rolewatch_index.posting_presence SET opening_id=%s WHERE opening_id=%s", (into_id, opening_id))
    conn.execute("""UPDATE rolewatch_index.openings o SET
                        identity_keys=ARRAY(SELECT DISTINCT unnest(o.identity_keys || n.identity_keys) ORDER BY 1),
                        published_at=LEAST(o.published_at,n.published_at)
                    FROM rolewatch_index.openings n WHERE o.id=%s AND n.id=%s""", (into_id, opening_id))
    conn.execute("""UPDATE rolewatch_index.openings SET state='merged',merged_into=%s,
                        dedup_checked_at=COALESCE(dedup_checked_at,now()) WHERE id=%s""", (into_id, opening_id))
    affected = set() if revisions is None else revisions
    refresh_openings(conn, [into_id], revisions=affected)
    # Screening locks an account's jobs in this order too.
    conn.execute("SELECT 1 FROM jobs WHERE opening_id IN (%s,%s) ORDER BY workspace_id,id FOR UPDATE", (opening_id, into_id))
    affected.update(row["workspace_id"] for row in conn.execute(
        """UPDATE jobs SET opening_id=o.id,live=o.state='open' FROM rolewatch_index.openings o
           WHERE o.id=%s AND jobs.opening_id=%s RETURNING workspace_id""", (into_id, opening_id)))
    keep_one_job(conn, [into_id], revisions=affected)
    conn.execute("""INSERT INTO rolewatch_index.opening_merges
                        (opening_id,into_id,method,evidence,keys_added,posting_keys)
                    VALUES (%s,%s,%s,%s,%s,%s)""",
                 (opening_id, into_id, method, Jsonb(evidence),
                  sorted(set(opening["identity_keys"]) - set(into["identity_keys"])), posting_keys))
    if revisions is None:
        revise_inboxes(conn, affected)
    return True


def refresh_openings(conn, opening_ids, *, revisions=None):
    """Show the latest live posting, or retain the last observation for a closed opening.

    Writers save several sources at once. Each locks the openings first, so it decides from the postings the other
    writers have committed, and two boards removing one opening at once cannot both leave it open. Returns how many
    it closed."""
    if not opening_ids:
        return 0
    conn.execute("SELECT 1 FROM rolewatch_index.openings WHERE id=ANY(%s) ORDER BY id FOR UPDATE", (opening_ids,))
    # A closed opening keeps the version it showed, unless a merge or its reversal moved that one away.
    latest = index_text.describe(conn, conn.execute(f"""
        SELECT o.id,p.present,CASE WHEN p.version_id<>o.current_version_id THEN p.version_id END AS version_id,
               CASE WHEN p.version_id<>o.current_version_id THEN p.posting END AS posting
        FROM rolewatch_index.openings o CROSS JOIN LATERAL (
            SELECT p.version_id,p.present,v.posting FROM rolewatch_index.posting_presence p
            JOIN rolewatch_index.posting_versions v ON v.id=p.version_id
            JOIN rolewatch_index.sources s ON s.id=p.source_id
            WHERE p.opening_id=o.id
            -- An employer's own posting shows ahead of a feed ad for the same opening.
            ORDER BY p.present DESC,(s.kind=ANY(%s)),{LAST_SEEN} DESC,v.version LIMIT 1) p
        WHERE o.id=ANY(%s) AND (p.present OR NOT EXISTS (
            SELECT FROM rolewatch_index.posting_versions v WHERE (v.id,v.opening_id)=(o.current_version_id,o.id)))
    """, (list(FEEDS), opening_ids)))
    rows = conn.execute("""
        UPDATE rolewatch_index.openings o SET
            current_version_id=COALESCE(latest.version_id,o.current_version_id),
            title=COALESCE(latest.title,o.title),
            state=CASE WHEN latest.present THEN 'open' ELSE 'closed' END,
            closed_at=CASE WHEN latest.present IS NOT TRUE THEN COALESCE(o.closed_at,now()) END
        FROM rolewatch_index.openings old
        LEFT JOIN unnest(%s::bigint[],%s::bigint[],%s::text[],%s::boolean[]) latest(id,version_id,title,present) USING (id)
        WHERE o.id=old.id AND old.id=ANY(%s)
          AND (latest.version_id IS NOT NULL OR o.state<>CASE WHEN latest.present THEN 'open' ELSE 'closed' END)
        RETURNING o.id,o.state,old.state AS was
    """, ([row["id"] for row in latest], [row["version_id"] for row in latest],
          [row["posting"] and row["posting"]["title"] for row in latest],
          [row["present"] for row in latest], opening_ids)).fetchall()
    changed = [row["id"] for row in rows if (row["was"] == "open") != (row["state"] == "open")]
    if changed:
        # Screening locks an account's jobs in this order too.
        affected = {row["workspace_id"] for row in conn.execute("""
            WITH changed_jobs AS (
                SELECT j.workspace_id,j.id,o.state='open' AS live
                FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id
                WHERE j.opening_id=ANY(%s) ORDER BY j.workspace_id,j.id FOR UPDATE OF j
            )
            UPDATE jobs j SET live=c.live FROM changed_jobs c
            WHERE (j.workspace_id,j.id)=(c.workspace_id,c.id) RETURNING j.workspace_id""", (changed,))}
        if revisions is None:
            revise_inboxes(conn, affected)
        else:
            revisions.update(affected)
    return sum(row["state"] == "closed" != row["was"] for row in rows)


def unmerge_opening(conn, opening_id):
    """Reverse an opening's merge: return its postings, sources, and identity keys. Returns whether one was reversed."""
    merge = conn.execute("""SELECT * FROM rolewatch_index.opening_merges WHERE opening_id=%s AND reversed_at IS NULL
                            FOR UPDATE""", (opening_id,)).fetchone()
    if merge is None:
        return False
    into_id = merge["into_id"]
    into = conn.execute("""SELECT state FROM rolewatch_index.openings WHERE id IN (%s,%s) ORDER BY id FOR UPDATE""",
                        (into_id, opening_id)).fetchall()[0]
    if into["state"] == "merged":
        # Its postings now sit one merge further on, so that merge is reversed first.
        raise ValueError(f"Reverse the merge of opening {into_id} first.")
    # Versions the older opening saved from these postings after the merge go back with them.
    listed = conn.execute("""SELECT source_id,posting_key,version_id FROM rolewatch_index.posting_presence
                             WHERE opening_id=%s AND posting_key=ANY(%s)""", (into_id, merge["posting_keys"])).fetchall()
    moved = _move_versions(conn, into_id, opening_id, listed)
    conn.execute("""UPDATE rolewatch_index.posting_presence SET opening_id=%s
                    WHERE opening_id=%s AND posting_key=ANY(%s)""", (opening_id, into_id, merge["posting_keys"]))
    # A workspace job that started from a returned posting follows it, also one that gave way to another job.
    affected = {row["workspace_id"] for row in conn.execute(
        """WITH returning_jobs AS (
               SELECT workspace_id,id FROM jobs WHERE (opening_id=%s OR opening_id IS NULL)
               AND posting->>'key'=ANY(%s) ORDER BY workspace_id,id FOR UPDATE
           )
           UPDATE jobs j SET opening_id=%s,live=false FROM returning_jobs r
           WHERE (j.workspace_id,j.id)=(r.workspace_id,r.id) RETURNING j.workspace_id""",
        (into_id, merge["posting_keys"], opening_id))}
    keep_one_job(conn, [opening_id], revisions=affected)
    returned = {key for posting in moved for key in posting_identity_keys(posting)}
    held = [row["posting"] for row in index_text.describe(conn, conn.execute(
        "SELECT posting FROM rolewatch_index.posting_versions WHERE opening_id=%s", (into_id,)))]
    kept = {key for posting in held for key in posting_identity_keys(posting)}
    # The older opening dates from its earliest remaining posting, so the postings of its other merges keep theirs.
    published = min(filter(None, (published_time(posting.get("raw") or {}) for posting in held)), default=None)
    conn.execute("""UPDATE rolewatch_index.openings SET published_at=%s,identity_keys=ARRAY(
                        SELECT unnest(identity_keys) EXCEPT SELECT unnest(%s::text[]) ORDER BY 1) WHERE id=%s""",
                 (published, sorted((set(merge["keys_added"]) | returned) - kept), into_id))
    conn.execute("""UPDATE rolewatch_index.openings SET merged_into=NULL,
                        identity_keys=ARRAY(SELECT DISTINCT unnest(identity_keys || %s::text[]) ORDER BY 1)
                    WHERE id=%s""", (sorted(returned), opening_id))
    refresh_openings(conn, [into_id, opening_id], revisions=affected)
    conn.execute("UPDATE rolewatch_index.opening_merges SET reversed_at=now() WHERE id=%s", (merge["id"],))
    revise_inboxes(conn, affected)
    return True


def unsigned_openings(conn, after, limit):
    """Openings whose current version dedup has not signed, after an ID, with the fields signing reads: the posting, the
    account its source is listed under, and its board facts. The batch is picked from openings alone first: joined
    straight to the versions, the planner misjudges how few rows match and reads every version for each batch."""
    return index_text.describe(conn, conn.execute("""
        WITH batch AS MATERIALIZED (
            SELECT id,current_version_id FROM rolewatch_index.openings
            WHERE signed_version_id IS DISTINCT FROM current_version_id AND state<>'merged' AND id>%s
            ORDER BY id LIMIT %s)
        SELECT o.id,o.current_version_id AS version_id,s.employer AS board_name,v.facts AS board_facts,v.posting
        FROM batch o
        JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
        JOIN rolewatch_index.sources s ON s.id=v.source_id
        ORDER BY o.id""", (after, limit)))


def opening_descriptions(conn, opening_ids):
    """The start of each opening's current description, where a slug's spelling is looked for."""
    if not opening_ids:
        return {}
    return {row["id"]: (row.get("posting", {}).get("description") or "")[:employer_names.SPELLING_TEXT_CHARS] or None
            for row in index_text.describe(conn, conn.execute(f"""
        SELECT o.id,vt.body AS description_body FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
        {index_text.TEXT_JOIN}
        WHERE o.id=ANY(%s)""", (list(opening_ids),)))}


def sign_openings(conn, signatures):
    """Save each opening's keys for its current version. When an opening's employer or role key changes, it is compared
    again, and so are the newer openings under its new keys: dedup looks only from newer to older, and those were
    compared while this one stood under other keys."""
    changed = conn.execute("""
        WITH r AS (SELECT r.*,x.employer_key AS old_employer,x.role_key AS old_role
                   FROM jsonb_to_recordset(%s) AS r(id bigint,version_id bigint,employer_key text,role_key text,
                                                    cities text[],countries text[])
                   JOIN rolewatch_index.openings x ON x.id=r.id)
        UPDATE rolewatch_index.openings o
        SET employer_key=r.employer_key,role_key=r.role_key,city_keys=r.cities,country_keys=r.countries,
            signed_version_id=r.version_id,
            dedup_checked_at=CASE WHEN (r.old_employer,r.old_role) IS NOT DISTINCT FROM (r.employer_key,r.role_key)
                                  THEN o.dedup_checked_at END
        FROM r
        -- A version published while signing waits for the next pass rather than taking another's keys.
        WHERE o.id=r.id AND o.current_version_id=r.version_id
        RETURNING o.id,o.employer_key,o.role_key,
                  (r.old_employer,r.old_role) IS DISTINCT FROM (r.employer_key,r.role_key) AS changed""",
                           (Jsonb(signatures),)).fetchall()
    if moved := [{"id": row["id"], "employer_key": row["employer_key"], "role_key": row["role_key"]}
                 for row in changed if row["changed"] and row["employer_key"] is not None]:
        conn.execute("""
            UPDATE rolewatch_index.openings n SET dedup_checked_at=NULL
            FROM jsonb_to_recordset(%s) AS m(id bigint,employer_key text,role_key text)
            WHERE (n.employer_key,n.role_key)=(m.employer_key,m.role_key) AND n.id>m.id
              AND n.state<>'merged' AND n.dedup_checked_at IS NOT NULL""", (Jsonb(moved),))


# A merge the recheck of past merges reversed keeps the pair apart for good. Other verdicts judged the postings as they
# were, so a pair compared again after its keys change is decided afresh.
_KEPT_APART = "d.verdict='different' AND d.method LIKE 'recheck%%'"


def kept_apart(conn, opening_ids):
    """The pairs, newer opening first, that a reversed merge keeps apart, among those of the given newer openings."""
    return {(row["opening_id"], row["other_id"]) for row in conn.execute(
        f"SELECT opening_id,other_id FROM rolewatch_index.dedup_decisions d WHERE opening_id=ANY(%s) AND {_KEPT_APART}",
        (list(opening_ids),))}


def dedup_pending(conn, after, limit):
    """Signed openings dedup has not compared yet, after an ID, oldest first."""
    return [row["id"] for row in conn.execute("""
        SELECT id FROM rolewatch_index.openings
        WHERE dedup_checked_at IS NULL AND state<>'merged' AND role_key IS NOT NULL AND id>%s
        ORDER BY id LIMIT %s""", (after, limit))]


# Places agree when either side names none, both name cities and share one, or else they share a country.
_PLACES_AGREE = """(cardinality(n.city_keys)+cardinality(n.country_keys)=0
    OR cardinality(o.city_keys)+cardinality(o.country_keys)=0
    OR CASE WHEN cardinality(n.city_keys)>0 AND cardinality(o.city_keys)>0 THEN n.city_keys && o.city_keys
            ELSE n.country_keys && o.country_keys END)"""


# The method of a pair that code could not settle, until the model is asked about it.
AWAITING_MODEL = "awaiting_model"


def dedup_awaiting_model(conn, after, limit):
    """Openings with a pair that waits for the model, after an ID, once someone's search has picked either side. A
    decision names the opening it compared, which may have merged since."""
    return [row["opening_id"] for row in conn.execute("""
        SELECT DISTINCT d.opening_id FROM rolewatch_index.dedup_decisions d
        JOIN rolewatch_index.openings n ON n.id=d.opening_id
        JOIN rolewatch_index.openings o ON o.id=d.other_id
        WHERE d.method='awaiting_model' AND d.opening_id>%s AND n.state<>'merged'
          AND EXISTS (SELECT FROM jobs j WHERE j.opening_id IN (n.id,COALESCE(o.merged_into,o.id)))
        ORDER BY 1 LIMIT %s""", (after, limit))]


def dedup_pairs(conn, opening_ids, closed_within):
    """Each opening's older openings of the same employer and role whose places agree, that are open, recently
    closed or not compared yet, and that no board has listed beside it, at most DEDUP_PAIRS_PER_OPENING: same places
    first, then openings with no place, then the role's DEDUP_RECENT_OPENINGS newest openings. Only index lookups, so a
    role with thousands of openings in other cities costs no more than a small one."""
    # A board that has listed both at once keeps them apart, and so does a merge the recheck reversed, so such openings
    # take no place in the budget.
    live = """o.state<>'merged' AND o.id<n.id AND (o.state='open' OR o.closed_at>now()-%(closed)s OR o.dedup_checked_at IS NULL)
        AND NOT """ + _LISTED_TOGETHER + """
        AND NOT EXISTS (SELECT FROM rolewatch_index.dedup_decisions d WHERE (d.opening_id,d.other_id)=(n.id,o.id)
                        AND """ + _KEPT_APART + ")"
    return [(row["new"], row["old"]) for row in conn.execute(f"""
        SELECT n.id AS new,o.id AS old FROM rolewatch_index.openings n
        CROSS JOIN LATERAL (
            SELECT c.id FROM (
                (SELECT o.id,0 AS rank FROM rolewatch_index.openings o
                 WHERE (o.employer_key,o.role_key,COALESCE(o.city_keys[1],''),COALESCE(o.country_keys[1],''))
                       =(n.employer_key,n.role_key,COALESCE(n.city_keys[1],''),COALESCE(n.country_keys[1],''))
                   AND (o.city_keys,o.country_keys)=(n.city_keys,n.country_keys) AND {live} ORDER BY o.id DESC LIMIT %(pairs)s)
                UNION ALL
                (SELECT o.id,1 FROM rolewatch_index.openings o
                 WHERE (o.employer_key,o.role_key,COALESCE(o.city_keys[1],''),COALESCE(o.country_keys[1],''))
                       =(n.employer_key,n.role_key,'','') AND (o.city_keys,o.country_keys)=('{{}}','{{}}')
                   AND cardinality(n.city_keys)+cardinality(n.country_keys)>0 AND {live} ORDER BY o.id DESC LIMIT %(pairs)s)
                UNION ALL
                (SELECT o.id,2 FROM (
                    SELECT o.id,o.city_keys,o.country_keys FROM rolewatch_index.openings o
                    WHERE (o.employer_key,o.role_key)=(n.employer_key,n.role_key) AND {live}
                    ORDER BY o.id DESC LIMIT %(recent)s) o
                 WHERE {_PLACES_AGREE})
            ) c GROUP BY c.id ORDER BY min(c.rank),c.id DESC LIMIT %(pairs)s
        ) o
        WHERE n.id=ANY(%(ids)s) AND n.employer_key IS NOT NULL AND n.role_key<>''
        ORDER BY n.id,o.id""", {"closed": closed_within, "pairs": DEDUP_PAIRS_PER_OPENING,
                                "recent": DEDUP_RECENT_OPENINGS, "ids": list(opening_ids)})]


def dedup_postings(conn, opening_ids):
    """The fields dedup compares from each opening's current posting, with the sources that list it now."""
    rows = index_text.describe(conn, conn.execute(f"""
        SELECT o.id,e.name AS employer,v.facts AS board_facts,v.posting,vt.body AS description_body,
               ARRAY(SELECT DISTINCT source_id FROM rolewatch_index.posting_presence
                     WHERE opening_id=o.id AND present ORDER BY 1) AS sources
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
        {index_text.TEXT_JOIN}
        LEFT JOIN rolewatch_index.employers e ON e.key=o.employer_key
        WHERE o.id=ANY(%s)""", (list(opening_ids),)))
    return [row | {"posting": row["posting"] | {"company": row["employer"] or row["posting"]["company"]}} for row in rows]


def record_dedup_decisions(conn, opening_id, decisions):
    """Save the verdict dedup reached on each pair, with its method and evidence."""
    if decisions:
        conn.execute("""
            INSERT INTO rolewatch_index.dedup_decisions (opening_id,other_id,verdict,method,evidence)
            SELECT %s,other_id,verdict,method,evidence
            FROM jsonb_to_recordset(%s) AS r(other_id bigint,verdict text,method text,evidence jsonb)
            ON CONFLICT (opening_id,other_id) DO UPDATE
            SET verdict=EXCLUDED.verdict,method=EXCLUDED.method,evidence=EXCLUDED.evidence,decided_at=now()""",
                     (opening_id, Jsonb([{"other_id": other, "verdict": verdict, "method": evidence["method"],
                                          "evidence": {k: v for k, v in evidence.items() if k != "method"}}
                                         for other, verdict, evidence in decisions])))


def mark_dedup_checked(conn, opening_ids):
    """Mark openings compared. What an earlier comparison left for the model goes, so save the new decisions after."""
    conn.execute("DELETE FROM rolewatch_index.dedup_decisions WHERE opening_id=ANY(%s) AND method='awaiting_model'",
                 (list(opening_ids),))
    conn.execute("UPDATE rolewatch_index.openings SET dedup_checked_at=now() WHERE id=ANY(%s)", (list(opening_ids),))
