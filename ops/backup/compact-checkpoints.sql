\set ON_ERROR_STOP on
SET lock_timeout = '250ms';
SET statement_timeout = '30s';

SELECT pg_try_advisory_lock(111923) AS acquired \gset
\if :acquired
\else
    \echo checkpoint_compaction skipped: another maintenance session is running
    \quit
\endif

-- Reserve 1 GiB for estimated filesystem overhead, WAL growth, and small table rewrites.
SELECT (SELECT sum(pg_database_size(oid)) FROM pg_database)
       + (SELECT coalesce(sum(size), 0) FROM pg_ls_waldir())
       + 1073741824 < :'volume_bytes'::bigint AS has_headroom \gset
\if :has_headroom
\else
    \echo checkpoint_compaction skipped: insufficient estimated volume headroom
    \quit
\endif

-- A pre-existing snapshot may force the rewrite to copy deleted row versions.
SELECT NOT EXISTS (
    SELECT FROM pg_stat_activity
    WHERE pid<>pg_backend_pid() AND backend_xmin IS NOT NULL AND xact_start < now()-interval '30 seconds'
) AND NOT EXISTS (SELECT FROM pg_replication_slots WHERE xmin IS NOT NULL)
  AND NOT EXISTS (SELECT FROM pg_prepared_xacts) AS safe_snapshot \gset
\if :safe_snapshot
\else
    \echo checkpoint_compaction skipped: old snapshots or prepared transactions
    \quit
\endif

CREATE TEMP TABLE checkpoint_sizes (relation regclass, before_bytes bigint, retained_bytes bigint);

-- Read the row and TOAST pointer sizes without fetching the external payloads.
-- Add space per row for heap and index overhead.
WITH large_tables AS (
    SELECT relid, schemaname, relname, pg_total_relation_size(relid) AS bytes
    FROM pg_stat_user_tables
    WHERE (schemaname='public' OR schemaname ~ '^rw_[0-9a-f]{32}$')
      AND relname IN ('checkpoints','checkpoint_blobs','checkpoint_writes')
      AND pg_total_relation_size(relid)>=67108864
    ORDER BY bytes DESC LIMIT 10
)
SELECT format(
    'INSERT INTO checkpoint_sizes SELECT %L::regclass, %s, coalesce(sum(256 + %s),0) FROM ONLY %I.%I',
    relid::regclass, bytes,
    string_agg(format('coalesce(pg_column_size(%I),0)', attname), ' + ' ORDER BY attnum),
    schemaname, relname
)
FROM large_tables JOIN pg_attribute ON attrelid=relid AND attnum>0 AND NOT attisdropped
GROUP BY relid, bytes, schemaname, relname
ORDER BY bytes DESC
\gexec

-- Each table gets its own lock and transaction. A busy table can wait for the next backup.
DELETE FROM checkpoint_sizes WHERE retained_bytes>67108864 OR retained_bytes>before_bytes/4;
SELECT format('VACUUM (FULL, SKIP_LOCKED) %s', relation)
FROM checkpoint_sizes ORDER BY before_bytes DESC
\gexec

SELECT jsonb_build_object(
    'message','checkpoint_compaction',
    'tables_considered',count(*),
    'bytes_reclaimed',coalesce(sum(greatest(before_bytes-pg_total_relation_size(relation),0)),0)
)
FROM checkpoint_sizes;
