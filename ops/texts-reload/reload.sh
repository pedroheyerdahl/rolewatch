#!/bin/bash
# Reload rolewatch_index.posting_versions into the shared text store (release 69 -> 70, docs/OPERATIONS.md) through the
# backup bucket. Run with the worker at 0 replicas and no other index writer.
#   MODE=check     exports 2000 rows through the image (nothing changes)
#   MODE=export    posting_versions (full backup, description split out), dictionary samples and in-use board facts
#                  to the bucket, each verified by row count
#   MODE=truncate  empties posting_versions and version_board_facts (needs a verified export); then deploy 70
#   MODE=load      needs migration 70 applied: loads the export, board facts, indexes, reindexes the two bloated
#                  openings queue indexes, analyzes and checks
# A failed load leaves the export untouched: truncate posting_versions (and texts if wanted) and run MODE=load again.
# Rolling back to release 69 means restoring the export with each description put back in its payload
# (posting || {"description": description}) on a database restored to schema 69.
# The service sleeps after its mode so its logs stay readable; delete it after.
set -euo pipefail
: "${DATABASE_URL:?}" "${BACKUP_BUCKET:?}" "${BACKUP_ENDPOINT:?}" "${MODE:?}" "${PREFIX:?}"
export AWS_DEFAULT_REGION=auto
aws configure set default.s3.addressing_style virtual
s3() { aws --endpoint-url "$BACKUP_ENDPOINT" s3 "$@"; }
get() { s3 cp "s3://$BACKUP_BUCKET/$PREFIX/$1" - --only-show-errors; }
put() { s3 cp - "s3://$BACKUP_BUCKET/$PREFIX/$1" --expected-size 20000000000 --only-show-errors; }
q() { psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -XAtc "$1"; }
log() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }
T=${TEXTS:-/usr/local/bin/texts.py}
schema() { q "SELECT max(version) FROM rolewatch_control.schema_migrations"; }

if [ "$MODE" = check ]; then
  python $T export | head -2000 | zstd -3 -q | put check.csv.zst || true
  log "check: $(get check.csv.zst | zstd -dcq | wc -l) rows exported through the image"
elif [ "$MODE" = export ]; then
  test "$(schema)" = 69
  test "$(q "SELECT count(*) FROM pg_stat_activity WHERE application_name ILIKE '%worker%'")" = 0 \
    || { log "worker sessions present: stop the worker first"; exit 1; }
  q "SELECT now()" | put started
  for part in pv samples boards; do
    log "exporting $part"
    python $T "$( [ $part = pv ] && echo export || echo $part )" | zstd -3 -T0 -q | put "$part.csv.zst"
    get "$part.csv.zst" | zstd -dcq | python -c 'import csv,sys; csv.field_size_limit(sys.maxsize); print(sum(1 for _ in csv.reader(sys.stdin)))' \
      | put "$part.count"
    log "verified $part: $(get "$part.count") rows in the bucket"
  done
  # The export is the backup: every row of the table, read back from the bucket.
  test "$(get pv.count)" = "$(q "SELECT count(*) FROM rolewatch_index.posting_versions")"
  get pv.csv.zst | zstd -dcq | python -c 'import csv,sys; csv.field_size_limit(sys.maxsize); print(sum(r[-1]=="t" for r in csv.reader(sys.stdin)))' \
    | put kept.count
  log "kept by the load: $(get kept.count)"
  log "export done"
elif [ "$MODE" = truncate ]; then
  test "$(schema)" = 69
  test "$(get pv.count)" = "$(q "SELECT count(*) FROM rolewatch_index.posting_versions")" \
    || { log "the table changed since the export: export again"; exit 1; }
  # Committed on its own: an uncommitted truncate keeps the old files, and the disk has no room for both.
  q "SET lock_timeout='60s'; TRUNCATE rolewatch_index.version_board_facts, rolewatch_index.posting_versions"
  log "truncated; now deploy release 70 (railway redeploy -s api) and run MODE=load"
elif [ "$MODE" = load ]; then
  test "$(schema)" = 70
  get samples.csv.zst | zstd -dcq > /tmp/samples.csv
  q "DROP INDEX IF EXISTS rolewatch_index.posting_versions_embedding_key, rolewatch_index.posting_versions_read_digest,
     rolewatch_index.posting_versions_description_digest"
  log "loading posting_versions and texts"
  get pv.csv.zst | zstd -dcq | python $T load /tmp/samples.csv
  log "indexing"
  q "SET maintenance_work_mem='1GB'; SET statement_timeout=0;
     CREATE INDEX posting_versions_embedding_key ON rolewatch_index.posting_versions (embedding_key);
     CREATE INDEX posting_versions_read_digest ON rolewatch_index.posting_versions (read_digest);
     CREATE INDEX posting_versions_description_digest ON rolewatch_index.posting_versions (description_digest);"
  # Merges that ran after the export started moved versions after its snapshot: move them again, as merge_openings does.
  since=$(get started)
  log "merges since the export: $(q "SELECT count(*) FROM rolewatch_index.opening_merges WHERE merged_at>='$since' AND reversed_at IS NULL")"
  psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -X <<SQL
SET statement_timeout=0;
DO \$\$ DECLARE m record; BEGIN
  FOR m IN SELECT opening_id,into_id,posting_keys FROM rolewatch_index.opening_merges
           WHERE merged_at >= '$since' AND reversed_at IS NULL ORDER BY merged_at,id LOOP
    DELETE FROM rolewatch_index.posting_versions n
    WHERE n.opening_id=m.opening_id AND n.posting->>'key'=ANY(m.posting_keys)
      AND EXISTS (SELECT FROM rolewatch_index.posting_versions o WHERE o.opening_id=m.into_id AND o.version=n.version);
    UPDATE rolewatch_index.posting_versions SET opening_id=m.into_id
    WHERE opening_id=m.opening_id AND posting->>'key'=ANY(m.posting_keys);
  END LOOP; END \$\$;
SQL
  log "loading version_board_facts"
  q "CREATE TABLE rolewatch_index.reload_board_facts (LIKE rolewatch_index.version_board_facts)"
  get boards.csv.zst | zstd -dcq | psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -Xc \
    "\\copy rolewatch_index.reload_board_facts (version,opening_id,revision,facts,location_digest) FROM STDIN WITH (FORMAT csv, NULL '\\N')"
  q "SET statement_timeout=0;
     INSERT INTO rolewatch_index.version_board_facts (version,opening_id,revision,facts,location_digest)
     SELECT r.version,r.opening_id,r.revision,r.facts,r.location_digest FROM rolewatch_index.reload_board_facts r
     JOIN rolewatch_index.posting_versions v USING (opening_id,version) ON CONFLICT DO NOTHING;
     DROP TABLE rolewatch_index.reload_board_facts"
  log "board facts: $(q "SELECT count(*) FROM rolewatch_index.version_board_facts") of $(get boards.count) exported"
  log "reindexing the openings queue indexes"
  # openings_unsigned is created by the worker (index_match), so a fresh database may not have it yet.
  for index in openings_dedup_pending openings_unsigned; do
    if [ -n "$(q "SELECT to_regclass('rolewatch_index.$index')")" ]; then q "REINDEX INDEX CONCURRENTLY rolewatch_index.$index"; fi
  done
  q "SET statement_timeout=0; ANALYZE rolewatch_index.posting_versions; ANALYZE rolewatch_index.texts;
     ANALYZE rolewatch_index.version_board_facts"
  # Acceptance: the worker starts only on a complete index.
  check() { local n; n=$(q "$2"); log "$1: $n"; test "$n" = 0 || { log "check failed: fix and run MODE=load again"; exit 1; }; }
  check "open or closed openings without their current version" "SELECT count(*) FROM rolewatch_index.openings o WHERE o.state<>'merged' AND NOT EXISTS (SELECT FROM rolewatch_index.posting_versions v WHERE v.opening_id=o.id AND v.version=o.current_version)"
  check "presence rows without their version" "SELECT count(*) FROM rolewatch_index.posting_presence p WHERE NOT EXISTS (SELECT FROM rolewatch_index.posting_versions v WHERE (v.opening_id,v.version)=(p.opening_id,p.version))"
  check "versions with a description in the payload" "SELECT count(*) FROM rolewatch_index.posting_versions WHERE posting ? 'description'"
  test "$(q "SELECT count(*) FROM rolewatch_index.posting_versions")" -ge "$(get kept.count)" \
    || { log "check failed: fewer versions than the export kept"; exit 1; }
  q "SELECT 'sizes: '||string_agg(c||' '||pg_size_pretty(pg_total_relation_size('rolewatch_index.'||c)),', ')
     FROM unnest(ARRAY['posting_versions','texts','version_board_facts','openings']) c" | while read -r l; do log "$l"; done
  log "load done: start the worker"
fi
sleep infinity
