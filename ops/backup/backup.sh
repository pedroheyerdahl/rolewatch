#!/bin/sh
set -eu

: "${DATABASE_URL:?missing DATABASE_URL}"
: "${BACKUP_BUCKET:?missing BACKUP_BUCKET}"
: "${BACKUP_ENDPOINT:?missing BACKUP_ENDPOINT}"

umask 077
scratch=$(mktemp -d)
trap 'rm -r "$scratch"' EXIT
export AWS_CONFIG_FILE="$scratch/aws-config"
export AWS_DEFAULT_REGION=auto
aws configure set default.s3.addressing_style virtual

weekday=$(date -u +%u)
# Embeddings are almost half an archive and a saved one never changes, so only the archive for Sunday holds them.
set --
[ "$weekday" = 7 ] || set -- --exclude-table-data=rolewatch_index.embeddings

archive="$scratch/rolewatch.dump"
pg_dump --dbname="$DATABASE_URL" --format=custom --compress=zstd:3 \
    --no-owner --file="$archive" "$@"
pg_restore --list "$archive" >/dev/null

key="rolewatch/daily-$weekday.dump"
aws --endpoint-url "$BACKUP_ENDPOINT" s3 cp "$archive" "s3://$BACKUP_BUCKET/$key" --only-show-errors
bytes=$(aws --endpoint-url "$BACKUP_ENDPOINT" s3api head-object \
    --bucket "$BACKUP_BUCKET" --key "$key" --query ContentLength --output text)
test "$bytes" = "$(wc -c < "$archive" | tr -d ' ')"
printf 'Verified backup %s (%s bytes)\n' "$key" "$bytes"
