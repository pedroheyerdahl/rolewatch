\set ON_ERROR_STOP on
BEGIN READ ONLY;
SET LOCAL statement_timeout = '15s';
SET LOCAL lock_timeout = '2s';

WITH largest_tables AS (
    SELECT schemaname AS schema,
           relname AS name,
           sum(pg_total_relation_size(relid)) AS total_bytes,
           sum(pg_indexes_size(relid)) AS index_bytes,
           sum(pg_table_size(relid) - pg_relation_size(relid)) AS toast_and_auxiliary_bytes,
           sum(n_live_tup) AS estimated_live_rows,
           sum(n_dead_tup) AS estimated_dead_rows,
           max(last_autovacuum) AS most_recent_autovacuum,
           min(last_autovacuum) AS oldest_recorded_autovacuum,
           count(*) FILTER (WHERE last_autovacuum IS NULL) AS tables_without_recorded_autovacuum
    FROM pg_stat_user_tables
    WHERE schemaname IN ('public', 'rolewatch_control', 'rolewatch_index')
    GROUP BY schemaname, relname
    ORDER BY total_bytes DESC, schemaname, relname
    LIMIT 10
)
SELECT jsonb_build_object(
    'checked_at', now(),
    'database_bytes', pg_database_size(current_database()),
    'wal_bytes', (SELECT coalesce(sum(size), 0) FROM pg_ls_waldir()),
    'autovacuum', current_setting('autovacuum'),
    'largest_tables', coalesce((SELECT jsonb_agg(to_jsonb(largest_tables) ORDER BY total_bytes DESC, schema, name)
                               FROM largest_tables), '[]'::jsonb)
);

ROLLBACK;
