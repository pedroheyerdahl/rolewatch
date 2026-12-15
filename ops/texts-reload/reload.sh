#!/bin/bash
# Reload rolewatch_index.posting_versions into the shared text store (release 69 -> 70, docs/OPERATIONS.md) through the
# backup bucket, with every index writer paused (worker at 0 replicas).
#   MODE=export    schema 69: posting_versions (the whole table, which is the backup), dictionary samples and the board
#                  facts of versions in use, each read back from the bucket and counted, then a manifest
#   MODE=truncate  schema 69: empties both tables, only after a complete export with no index write since it began
#   MODE=load      schema 70: resets what an earlier attempt left, loads, indexes and checks; safe to rerun until it
#                  succeeds, refused once it has
# The service sleeps after its mode so its logs stay readable; delete it after.
set -euo pipefail
: "${DATABASE_URL:?}" "${BACKUP_BUCKET:?}" "${BACKUP_ENDPOINT:?}" "${MODE:?}" "${PREFIX:?}"
export AWS_DEFAULT_REGION=auto
aws configure set default.s3.addressing_style virtual
s3() { aws --endpoint-url "$BACKUP_ENDPOINT" s3 "$@"; }
get() { s3 cp "s3://$BACKUP_BUCKET/$PREFIX/$1" - --only-show-errors; }
put() { s3 cp - "s3://$BACKUP_BUCKET/$PREFIX/$1" --expected-size 20000000000 --only-show-errors; }
has() { s3 ls "s3://$BACKUP_BUCKET/$PREFIX/$1" >/dev/null 2>&1; }
q() { psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -XAtc "$1"; }
log() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }
fail() { log "stopped: $*"; exit 1; }
T=${TEXTS:-/usr/local/bin/texts.py}
schema() { q "SELECT max(version) FROM rolewatch_control.schema_migrations"; }
# Rows the index schema has written. Only index writers change it; statistics reach it within a second of a commit.
writes() { q "SELECT sum(n_tup_ins+n_tup_upd+n_tup_del) FROM pg_stat_user_tables WHERE schemaname='rolewatch_index'"; }
rows() { python -c 'import csv,sys; csv.field_size_limit(sys.maxsize); print(sum(1 for _ in csv.reader(sys.stdin)))'; }
kept() { python -c 'import csv,sys; csv.field_size_limit(sys.maxsize); print(sum(r[-1]=="t" for r in csv.reader(sys.stdin)))'; }

if [ "$MODE" = export ]; then
  test "$(schema)" = 69 || fail "export needs schema 69"
  before=$(writes); sleep 70
  test "$(writes)" = "$before" || fail "the index is being written: stop the worker first"
  for part in pv samples boards; do
    log "exporting $part"
    python $T "$part" | zstd -3 -T0 -q | put "$part.csv.zst"
    n=$(get "$part.csv.zst" | zstd -dcq | rows); printf '%s' "$n" | put "$part.count"
    log "verified $part: $n rows in the bucket"
  done
  test "$(get pv.count)" = "$(q "SELECT count(*) FROM rolewatch_index.posting_versions")" || fail "pv count differs"
  test "$(get samples.count)" -gt 0 || fail "no dictionary samples"
  get pv.csv.zst | zstd -dcq | kept | put kept.count
  test "$(writes)" = "$before" || fail "the index was written during the export: export again"
  printf '%s' "$before" | put manifest
  log "export done: $(get kept.count) of $(get pv.count) versions kept by the load"
elif [ "$MODE" = truncate ]; then
  test "$(schema)" = 69 || fail "truncate needs schema 69"
  for part in manifest pv.count samples.count boards.count kept.count pv.csv.zst samples.csv.zst boards.csv.zst; do
    has "$part" || fail "the export is missing $part: export again"
  done
  test "$(writes)" = "$(get manifest)" || fail "the index was written since the export: export again"
  # Committed on its own: an uncommitted truncate keeps the old files, and the disk has no room for both.
  q "SET lock_timeout='60s'; TRUNCATE rolewatch_index.version_board_facts, rolewatch_index.posting_versions"
  log "truncated; now redeploy the API (release 70 migrates the empty table) and run MODE=load"
elif [ "$MODE" = load ]; then
  test "$(schema)" = 70 || fail "load needs schema 70"
  ! has loaded || fail "this export was loaded already"
  # Everything an earlier attempt wrote goes, so each attempt starts from the export alone.
  q "SET lock_timeout='60s'; TRUNCATE rolewatch_index.version_board_facts, rolewatch_index.posting_versions,
     rolewatch_index.texts, rolewatch_index.text_dictionaries;
     DROP INDEX IF EXISTS rolewatch_index.posting_versions_embedding_key, rolewatch_index.posting_versions_read_digest,
     rolewatch_index.posting_versions_description_digest"
  get samples.csv.zst | zstd -dcq > /tmp/samples.csv
  log "loading posting_versions and texts"
  get pv.csv.zst | zstd -dcq | python $T load /tmp/samples.csv
  log "indexing"
  q "SET maintenance_work_mem='1GB'; SET statement_timeout=0;
     CREATE INDEX posting_versions_embedding_key ON rolewatch_index.posting_versions (embedding_key);
     CREATE INDEX posting_versions_read_digest ON rolewatch_index.posting_versions (read_digest);
     CREATE INDEX posting_versions_description_digest ON rolewatch_index.posting_versions (description_digest);"
  # Every exported board fact belongs to a version the load keeps; the foreign key holds that.
  log "loading version_board_facts"
  get boards.csv.zst | zstd -dcq | psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -Xc \
    "\\copy rolewatch_index.version_board_facts (version,opening_id,revision,facts,location_digest) FROM STDIN WITH (FORMAT csv, NULL '\\N')"
  q "SET statement_timeout=0; ANALYZE rolewatch_index.posting_versions; ANALYZE rolewatch_index.texts;
     ANALYZE rolewatch_index.version_board_facts"
  # Acceptance: the worker starts only on a complete index.
  check() { local n; n=$(q "$2"); log "$1: $n (want $3)"; test "$n" = "$3" || fail "$1: run MODE=load again"; }
  check "versions loaded" "SELECT count(*) FROM rolewatch_index.posting_versions" "$(get kept.count)"
  check "board facts loaded" "SELECT count(*) FROM rolewatch_index.version_board_facts" "$(get boards.count)"
  check "openings without their current version" "SELECT count(*) FROM rolewatch_index.openings o WHERE o.state<>'merged'
    AND NOT EXISTS (SELECT FROM rolewatch_index.posting_versions v WHERE v.opening_id=o.id AND v.version=o.current_version)" 0
  check "listings without their version" "SELECT count(*) FROM rolewatch_index.posting_presence p WHERE NOT EXISTS (
    SELECT FROM rolewatch_index.posting_versions v WHERE (v.opening_id,v.version)=(p.opening_id,p.version))" 0
  check "descriptions left in payloads" "SELECT count(*) FROM rolewatch_index.posting_versions WHERE posting ? 'description'" 0
  date -u +%FT%TZ | put loaded
  q "SELECT 'sizes: '||string_agg(c||' '||pg_size_pretty(pg_total_relation_size('rolewatch_index.'||c)),', ')
     FROM unnest(ARRAY['posting_versions','texts','version_board_facts']) c" | while read -r l; do log "$l"; done
  log "load done: start the worker"
else
  fail "MODE is export, truncate or load"
fi
sleep infinity
