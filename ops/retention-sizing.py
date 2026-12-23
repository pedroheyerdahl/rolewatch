"""Measure retention pins on a disposable restored database."""
import argparse
import json

from rolewatch import index_retention as retention, job_store, store


def size(conn):
    return conn.execute(f"""
        WITH RECURSIVE roots AS (
            SELECT id, CASE WHEN closed_at<now()-make_interval(days=>%(delete)s) THEN 'delete'
                WHEN closed_at<now()-make_interval(days=>%(record)s) THEN 'record'
                ELSE 'excerpt' END AS age
            FROM rolewatch_index.openings
            WHERE state='closed' AND closed_at<now()-make_interval(days=>%(excerpt)s)
        ), family(root,id) AS (
            SELECT id,id FROM roots
            UNION ALL SELECT f.root,o.id FROM family f JOIN rolewatch_index.openings o ON o.merged_into=f.id
        ), pins AS (
            SELECT f.root, count(*) AS refs, count(DISTINCT j.workspace_id) AS workspaces,
                bool_and(coalesce(({job_store.UNTOUCHED}) AND j.surfaced_at IS NULL
                    AND j.posting_clicked_at IS NULL AND j.posting_first_opened_at IS NULL
                    AND a.state='complete' AND a.result->>'outcome'='excluded'
                    AND NOT EXISTS (SELECT FROM assessments p
                        WHERE (p.workspace_id,p.job_id)=(j.workspace_id,j.id)
                          AND p.state IN ('queued','running')),false)) AS only_exclusions
            FROM family f JOIN jobs j ON j.opening_id=f.id
            LEFT JOIN assessments a ON (a.workspace_id,a.job_id,a.version)=(j.workspace_id,j.id,j.current_version)
            GROUP BY f.root
        ), labels AS (
            SELECT DISTINCT f.root FROM family f JOIN rolewatch_index.posting_versions v ON v.opening_id=f.id
            WHERE v.read_digest=ANY(%(bench)s)
        ), cohorts AS (
            SELECT r.*, CASE WHEN p.refs IS NULL THEN 'unpinned'
                WHEN p.only_exclusions THEN 'only_untouched_exclusions' ELSE 'other_pin' END AS pin,
                coalesce(p.refs,0) AS refs, coalesce(p.workspaces,0) AS workspaces,
                l.root IS NOT NULL AS labeled
            FROM roots r LEFT JOIN pins p ON p.root=r.id LEFT JOIN labels l ON l.root=r.id
        ), candidates AS MATERIALIZED (
            SELECT f.id FROM cohorts c JOIN family f ON f.root=c.id
            WHERE c.age='delete' AND c.pin='only_untouched_exclusions' AND NOT c.labeled
        ), digests AS (
            SELECT DISTINCT v.description_digest AS digest FROM candidates c
            JOIN rolewatch_index.posting_versions v ON v.opening_id=c.id WHERE v.description_digest IS NOT NULL
        ), texts AS (
            SELECT pg_column_size(t.body) AS bytes,
                EXISTS (SELECT FROM rolewatch_index.posting_versions v
                    WHERE v.description_digest=t.digest AND NOT EXISTS (
                        SELECT FROM candidates c WHERE c.id=v.opening_id)) AS other_version,
                EXISTS (SELECT FROM jobs j WHERE j.description_digest=t.digest)
                  OR EXISTS (SELECT FROM assessments a WHERE a.description_digest=t.digest) AS workspace_ref
            FROM digests d JOIN rolewatch_index.texts t USING(digest)
        )
        SELECT jsonb_build_object(
            'cohorts',coalesce((SELECT jsonb_agg(to_jsonb(g) ORDER BY g.age,g.pin,g.labeled)
                FROM (SELECT age,pin,labeled,count(*) AS roots,sum(refs) AS job_refs,
                      count(*) FILTER (WHERE workspaces>1) AS multi_workspace_roots
                      FROM cohorts GROUP BY age,pin,labeled) g),'[]'::jsonb),
            'candidate_family_rows',(SELECT count(*) FROM candidates),
            'candidate_tuple_bytes',
                (SELECT coalesce(sum(pg_column_size(o.*)),0) FROM candidates c JOIN rolewatch_index.openings o USING(id))
                + (SELECT coalesce(sum(pg_column_size(v.*)),0) FROM candidates c
                   JOIN rolewatch_index.posting_versions v ON v.opening_id=c.id)
                + (SELECT coalesce(sum(pg_column_size(p.*)),0) FROM candidates c
                   JOIN rolewatch_index.posting_presence p ON p.opening_id=c.id),
            'compressed_texts',coalesce((SELECT jsonb_agg(to_jsonb(b) ORDER BY b.other_version,b.workspace_ref)
                FROM (SELECT other_version,workspace_ref,count(*) AS texts,sum(bytes) AS bytes
                      FROM texts GROUP BY other_version,workspace_ref) b),'[]'::jsonb)
        ) AS sizing
    """, {"excerpt": retention.EXCERPT_DAYS, "record": retention.RECORD_DAYS,
          "delete": retention.DELETE_DAYS, "bench": retention.bench_digests()}).fetchone()["sizing"]


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    with store.db(control=True, read_snapshot=True) as conn:
        conn.execute("SET LOCAL statement_timeout='30s'")
        print(json.dumps(size(conn), indent=2))
