"""Transfer verified watched sightings to the index and retain unresolved state."""

from ..queues import SAME_BOARD, SAME_NATIVE_KEY


def migrate(conn, _from_version):
    conn.execute("ALTER TABLE index_job_openings ADD COLUMN ranked boolean NOT NULL DEFAULT true")
    conn.execute("""ALTER TABLE rolewatch_index.sources ADD COLUMN pending_closure text,
                    ADD COLUMN last_watched_read timestamptz, ADD COLUMN last_read_complete boolean""")
    conn.execute(LINK_EXISTING_POSTINGS)
    conn.execute("ALTER TABLE sources DROP COLUMN IF EXISTS title_triage")
    conn.execute("ALTER TABLE runs DROP COLUMN IF EXISTS greenhouse_pay_reads")


LINK_EXISTING_POSTINGS = f"""
    WITH RECURSIVE sightings AS MATERIALIZED (
        SELECT j.workspace_id,j.id,p.posting_key AS key,p.opening_id,
               ('ats:' || lower(p.posting_key))=ANY(j.identity_keys)
               AND ('ats:' || lower(p.posting_key))=ANY(o.identity_keys)
               AND o.merged_into IS NULL AND p.feed_missing_since IS NULL
               AND ((p.present AND o.state='open') OR (
                   NOT p.present AND o.state='closed' AND o.closed_at>s.last_seen_at
                   AND i.last_complete_read>=o.closed_at
               )) AS verified
        FROM sources w JOIN job_sources s ON (w.workspace_id,w.id)=(s.workspace_id,s.source_id)
        JOIN jobs j ON (j.workspace_id,j.id)=(s.workspace_id,s.job_id)
        LEFT JOIN rolewatch_index.sources i ON {SAME_BOARD} AND i.state='active' AND NOT i.aggregator
        LEFT JOIN rolewatch_index.posting_presence p ON p.source_id=i.id AND {SAME_NATIVE_KEY}
        LEFT JOIN rolewatch_index.openings o ON o.id=p.opening_id
        WHERE w.watched AND s.on_board AND j.duplicate_of IS NULL
    ), owned AS MATERIALIZED (
        SELECT workspace_id,id,min(key) AS key,min(opening_id) AS opening_id
        FROM sightings GROUP BY workspace_id,id
        HAVING bool_and(verified IS TRUE) AND count(DISTINCT opening_id)=1
    ), lineage AS (
        SELECT DISTINCT workspace_id,opening_id AS target,opening_id FROM owned
        UNION ALL
        SELECT l.workspace_id,l.target,o.id FROM lineage l
        JOIN rolewatch_index.openings o ON o.merged_into=l.opening_id AND o.state='merged'
    ), jobs_in_scope AS MATERIALIZED (
        SELECT j.workspace_id,j.id,j.posting->>'key' AS key,j.identity_keys
        FROM jobs j JOIN (SELECT DISTINCT workspace_id FROM owned) scope USING (workspace_id)
        WHERE j.duplicate_of IS NULL
    ), linked_owners AS MATERIALIZED (
        SELECT l.workspace_id,l.target,x.job_id FROM lineage l JOIN index_job_openings x
          ON (x.workspace_id,x.opening_id)=(l.workspace_id,l.opening_id)
    ), transferable AS MATERIALIZED (
        SELECT c.workspace_id,c.id,c.opening_id FROM owned c JOIN rolewatch_index.openings o ON o.id=c.opening_id
        WHERE NOT EXISTS (SELECT FROM rolewatch_index.posting_presence p
                          WHERE p.posting_key=c.key AND p.opening_id<>c.opening_id)
          AND NOT EXISTS (SELECT FROM index_job_openings x WHERE (x.workspace_id,x.job_id)=(c.workspace_id,c.id)
                          AND x.opening_id<>c.opening_id)
          AND NOT EXISTS (
              SELECT FROM jobs_in_scope j WHERE j.workspace_id=c.workspace_id AND j.id<>c.id
              AND (j.key=c.key OR j.identity_keys && o.identity_keys OR EXISTS (
                  SELECT FROM linked_owners l WHERE (l.workspace_id,l.target,l.job_id)=(c.workspace_id,c.opening_id,j.id)
              ))
          )
    ), linked AS (
        INSERT INTO index_job_openings(workspace_id,job_id,opening_id,ranked)
        SELECT workspace_id,id,opening_id,false FROM transferable ON CONFLICT DO NOTHING
    )
    UPDATE job_sources s SET on_board=false
    FROM transferable t,sources w
    WHERE (s.workspace_id,s.job_id)=(t.workspace_id,t.id)
      AND (s.workspace_id,s.source_id)=(w.workspace_id,w.id) AND w.watched AND s.on_board
"""
