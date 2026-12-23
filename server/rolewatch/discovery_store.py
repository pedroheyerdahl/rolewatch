"""Source discovery's records: coverage scorecards, employers without a source, searches and their yield."""
from datetime import timedelta

from psycopg.types.json import Jsonb

from .boards import ats_identity_key, board_identity, posting_key
from . import index_text


def save_coverage_scorecard(conn, sample, scorecard, crawl_run_id=None):
    conn.execute("""INSERT INTO rolewatch_index.coverage_scorecards (sample,crawl_run_id,scorecard)
                    VALUES (%s,%s,%s)""", (sample, crawl_run_id, Jsonb(scorecard)))


def last_coverage_scorecard(conn, sample):
    return conn.execute("""SELECT created_at FROM rolewatch_index.coverage_scorecards WHERE sample=%s
                           ORDER BY created_at DESC LIMIT 1""", (sample,)).fetchone()


def coverage_misses(conn, samples):
    """The misses of each sample's latest scorecard, in the samples' order."""
    latest = {row["sample"]: row["misses"] or [] for row in conn.execute("""
        SELECT DISTINCT ON (sample) sample, scorecard->'misses' AS misses FROM rolewatch_index.coverage_scorecards
        WHERE sample=ANY(%s) ORDER BY sample, created_at DESC""", (list(samples),))}
    return [miss for sample in samples for miss in latest.get(sample, ())]


# The active sources that list an employer's jobs: any active source holding an opening under its registry key, open
# or closed, so a board between openings still covers it. A board registered but not yet read covers it after its first
# read. Format it with the SQL that gives the key.
EMPLOYER_SOURCES = """
    SELECT DISTINCT i.id FROM rolewatch_index.openings o
    JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
    JOIN rolewatch_index.sources i ON i.id=p.source_id AND i.state='active'
    WHERE o.employer_key={} AND o.state<>'merged'"""


def uncovered_companies(conn):
    """Companies a workspace asked to cover that no active source lists, read across workspaces in a control transaction.

    A paused board does not count: the crawl no longer reads it, so discovery may find its replacement."""
    return [(row["key"], row["name"]) for row in conn.execute(f"""
        SELECT DISTINCT ON (c.key) c.key, c.name FROM covered_companies c
        JOIN rolewatch_control.workspaces w ON w.id=c.workspace_id AND w.blocked_at IS NULL
        WHERE NOT EXISTS ({EMPLOYER_SOURCES.format("c.key")})
          AND NOT EXISTS (SELECT FROM rolewatch_index.sources i WHERE i.id=c.source_id AND i.state='active')
        ORDER BY c.key, c.added_at""")]


def employers_waiting(conn):
    """Employer keys discovery looked up recently and retries only after their backoff."""
    return {row["employer_key"] for row in conn.execute(
        "SELECT employer_key FROM rolewatch_index.discovery_employers WHERE retry_at>now()")}


def record_employer_lookups(conn, employers, backoff_days):
    """Record one more lookup of each employer. The wait before the next one doubles with each lookup."""
    conn.cursor().executemany("""
        INSERT INTO rolewatch_index.discovery_employers (employer_key,employer,retry_at)
        VALUES (%(key)s,%(employer)s,now() + make_interval(days => %(first)s))
        ON CONFLICT (employer_key) DO UPDATE SET
            attempts=discovery_employers.attempts+1,
            retry_at=now() + make_interval(days => least(%(first)s * 2 ^ discovery_employers.attempts, %(last)s)::int)
    """, [{**employer, "first": backoff_days[0], "last": backoff_days[1]} for employer in employers])


def employer_source_urls(conn):
    """Registered sources that publish employers' own postings, by board_identity. An aggregator's postings are only
    leads."""
    return {board_identity(row["kind"], row["url"]) for row in conn.execute("""
        SELECT kind,url FROM rolewatch_index.sources WHERE NOT aggregator""")}


def saved_discovery_queries(conn, crawl, scope):
    return {row["query"] for row in conn.execute("""SELECT query FROM rolewatch_index.discovery_searches
                                                    WHERE crawl=%s AND scope=%s""", (crawl, scope))}


def save_discovery_search(conn, crawl, scope, query, urls, links, *, demand=None, parent=None, result_count=None):
    return conn.execute("""INSERT INTO rolewatch_index.discovery_searches
                            (crawl,query,scope,results,candidates,new_sources,source_ids,pending_links,
                             demand,result_urls,parent_search_id)
                            VALUES (%s,%s,%s,%s,0,0,'{}',%s,%s,%s,%s)
                            RETURNING id,scope,candidates,pending_links""",
                        (crawl, query, scope, len(urls) if result_count is None else result_count,
                         Jsonb({"urls": urls, "links": links}),
                         Jsonb(demand) if demand is not None else None, urls if demand is not None else None,
                         parent)).fetchone()


_DISCOVERY_READ_READY = """q.pending_links IS NULL AND NOT EXISTS (
                                      SELECT FROM rolewatch_index.sources s WHERE s.id=ANY(q.source_ids)
                                      AND s.state='active' AND NOT s.aggregator AND s.last_complete_read IS NULL
                                      AND (s.feed_read_at IS NULL OR s.feed_read_at < q.searched_at)
                                  ) AND NOT EXISTS (
                                      SELECT FROM rolewatch_index.discovery_exact_postings e
                                      JOIN rolewatch_index.sources s ON s.id=e.source_id
                                      WHERE e.search_id=q.id AND e.checked_at IS NULL AND s.state='active'
                                  )"""


def pending_discovery_cycles(conn, since):
    return conn.execute(f"""SELECT q.id,q.query,q.result_urls,q.source_ids,q.searched_at,q.agent_run_id,q.parent_search_id,
                                  COALESCE(q.demand,p.demand) AS demand,{_DISCOVERY_READ_READY} AS ready
        FROM rolewatch_index.discovery_searches q LEFT JOIN rolewatch_index.discovery_searches p ON p.id=q.parent_search_id
        WHERE q.searched_at>now()-%s AND q.verified_employers IS NULL
          AND (q.demand IS NOT NULL OR q.parent_search_id IS NOT NULL)
        ORDER BY q.id""", (since,)).fetchall()


def record_discovery_yield(conn, search_id, count):
    conn.execute("UPDATE rolewatch_index.discovery_searches SET verified_employers=%s WHERE id=%s", (count, search_id))


def discovery_cooled_groups(conn, since):
    return {row["key"] for row in conn.execute("""SELECT p.demand->>'key' AS key
        FROM rolewatch_index.discovery_searches p
        LEFT JOIN rolewatch_index.discovery_searches q ON q.parent_search_id=p.id
        WHERE p.searched_at>now()-%s AND p.demand IS NOT NULL
          AND p.verified_employers=0 AND (q.id IS NULL OR q.verified_employers=0)""", (since,))}


def discovery_groups_started(conn, label):
    return {row["key"] for row in conn.execute("""SELECT COALESCE(q.demand,p.demand)->>'key' AS key
               FROM rolewatch_index.discovery_searches q
               LEFT JOIN rolewatch_index.discovery_searches p ON p.id=q.parent_search_id
               WHERE q.crawl=%s AND (q.demand IS NOT NULL OR p.demand IS NOT NULL)""", (label,))}


def save_discovery_agent(conn, search_id, run_id):
    conn.execute("UPDATE rolewatch_index.discovery_searches SET agent_run_id=%s WHERE id=%s", (run_id, search_id))


def queue_discovery_exact(conn, leads):
    """Queue (search, board URL, requisition) leads under the registered board's spelling, which the crawl keys by."""
    if not leads:
        return
    registered = {board_identity("ashby", row["url"]): row for row in conn.execute(
        """SELECT id,url FROM rolewatch_index.sources
           WHERE kind='ashby' AND state='active' AND NOT aggregator AND lower(url)=ANY(%s)""",
        ([board_identity("ashby", board) for _, board, _ in leads],))}
    rows = [(source["id"], key := posting_key("ashby", source["url"], requisition), search_id, ats_identity_key(key))
            for search_id, board, requisition in leads if (source := registered.get(board_identity("ashby", board)))]
    if rows:
        conn.execute("""INSERT INTO rolewatch_index.discovery_exact_postings(source_id,posting_key,search_id)
            SELECT e.source_id,e.posting_key,e.search_id
            FROM unnest(%s::bigint[],%s::text[],%s::bigint[],%s::text[])
                WITH ORDINALITY AS e(source_id,posting_key,search_id,identity,position)
            WHERE NOT EXISTS (SELECT FROM rolewatch_index.openings o
                              WHERE o.state='open' AND o.identity_keys @> ARRAY[e.identity])
            ORDER BY e.position ON CONFLICT DO NOTHING""", tuple(map(list, zip(*rows, strict=True))))


def discovery_exact_targets(conn, source_id, listed, limit):
    return conn.execute("""SELECT posting_key FROM rolewatch_index.discovery_exact_postings
        WHERE source_id=%s AND posting_key<>ALL(%s::text[])
        ORDER BY attempted_at NULLS FIRST,posting_key LIMIT %s""", (source_id, listed, limit)).fetchall()


def discovery_exact_presence(conn, source, listed):
    """Feed omissions do not close requisitions that this board reads by exact page."""
    if not source.get("discovery_exact"):
        return listed, set()
    exact = {row["posting_key"] for row in conn.execute("""
        SELECT posting_key FROM rolewatch_index.discovery_exact_postings WHERE source_id=%s
    """, (source["id"],))}
    return set(listed) - exact, exact


def record_discovery_exact_checks(conn, source_id, keys, retry, gone):
    conn.execute("""UPDATE rolewatch_index.discovery_exact_postings
        SET checked_at=CASE WHEN posting_key=ANY(%s) THEN now() ELSE checked_at END,attempted_at=now()
        WHERE source_id=%s AND posting_key=ANY(%s)""", (keys, source_id, sorted(set(keys) | set(retry))))
    conn.execute("""DELETE FROM rolewatch_index.discovery_exact_postings
        WHERE source_id=%s AND posting_key=ANY(%s)""", (source_id, sorted(gone)))


def _meets_demand(option, demand):
    """Whether a board states a work option that hires where, and in the way, a discovery search asked for."""
    if option.get("uncertain") or demand["work_arrangements"] and option.get("mode") not in demand["work_arrangements"]:
        return False
    if (area := option.get("hiring_area")) is None:
        return option.get("mode") in ("onsite", "hybrid") and demand["residence"] in (option.get("worksite_countries") or ())
    return area == "anywhere" or demand["residence"] in area


def discovery_feedback(conn, cycle, url_keys, limit):
    # Read source-local posting presence first. Joining versions by their primary
    # key keeps the feedback read independent of the size of the shared index.
    found = conn.execute("""WITH observed AS (
        SELECT p.opening_id FROM unnest(%s::bigint[]) a(source_id)
        JOIN rolewatch_index.sources s ON s.id=a.source_id AND NOT s.aggregator
        JOIN rolewatch_index.posting_presence p ON p.source_id=s.id AND p.present
        UNION SELECT p.opening_id FROM rolewatch_index.discovery_exact_postings e
        JOIN rolewatch_index.posting_presence p USING (source_id,posting_key)
        WHERE e.search_id=%s AND p.present
      )
        SELECT o.employer_key,v.posting,v.facts AS board_facts
        FROM observed p JOIN rolewatch_index.openings o ON o.id=p.opening_id
        JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
        WHERE o.state='open' AND o.first_seen>=%s AND o.role_key=%s AND o.employer_key IS NOT NULL
        ORDER BY o.employer_key,o.id""",
        (cycle["source_ids"], cycle["id"], cycle["searched_at"], cycle["demand"]["title"])).fetchall()
    recent = {}
    for row in found:
        if len(recent) == limit:
            break
        claims = (index_text.unpack(conn, row["board_facts"]).get("work_options") or {}).get("claims", ())
        if row["employer_key"] not in recent and any(_meets_demand(claim["value"], cycle["demand"]) for claim in claims):
            recent[row["employer_key"]] = index_text.unpack(conn, row["posting"]).get("url")
    recent = [{"employer_key": key, "url": url} for key, url in recent.items()]
    indexed = conn.execute("""SELECT identity_keys,state FROM rolewatch_index.openings
                            WHERE identity_keys && %s::text[] AND state IN ('open','closed')""",
                           (list(url_keys),)).fetchall() if url_keys else []
    return recent, indexed


def pending_discovery_searches(conn, *, new_only=False):
    # Retry validation for a week. Keep unread paid responses until they have been processed once.
    if not new_only:
        conn.execute("""UPDATE rolewatch_index.discovery_searches SET pending_links=NULL
                    WHERE pending_links ? 'boards' AND searched_at <= now() - %s""", (timedelta(days=7),))
    return conn.execute("""SELECT id,scope,candidates,pending_links FROM rolewatch_index.discovery_searches
                           WHERE pending_links IS NOT NULL AND (NOT %s OR pending_links ? 'urls') ORDER BY id""",
                        (new_only,)).fetchall()


def record_discovery_validation(conn, counts, retryable):
    conn.cursor().executemany("""UPDATE rolewatch_index.discovery_searches
                                 SET candidates=%s,pending_links=%s WHERE id=%s""",
                              [(count, Jsonb({"boards": retryable[search_id]}) if search_id in retryable else None,
                                search_id) for search_id, count in counts.items()])


def public_discovery_roles(conn, keys):
    return {row["role"] for row in conn.execute("""SELECT k.role FROM unnest(%s::text[]) k(role)
                                                   WHERE EXISTS (SELECT 1 FROM rolewatch_index.openings o
                                                                 WHERE o.role_key=k.role AND o.state<>'merged')""",
                                                (sorted(keys),))}


def recent_discovery_searches(conn, since, limit):
    return conn.execute("""SELECT q.query,q.results,q.candidates,q.new_sources,q.verified_employers,
                                  COALESCE(q.demand,p.demand)-'key' AS demand
                           FROM rolewatch_index.discovery_searches q
                           LEFT JOIN rolewatch_index.discovery_searches p ON p.id=q.parent_search_id
                           WHERE q.scope='demand' AND q.searched_at>now()-%s ORDER BY q.id DESC LIMIT %s""",
                        (since, limit)).fetchall()
