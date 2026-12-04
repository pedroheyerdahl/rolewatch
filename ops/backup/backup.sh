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

archive="$scratch/rolewatch.dump"
pg_dump --dbname="$DATABASE_URL" --format=custom --compress=zstd:3 \
    --no-owner --no-privileges --file="$archive"
pg_restore --list "$archive" >/dev/null

weekday=$(date -u +%u)
key="rolewatch/daily-$weekday.dump"
aws --endpoint-url "$BACKUP_ENDPOINT" s3 cp "$archive" "s3://$BACKUP_BUCKET/$key" --only-show-errors
bytes=$(aws --endpoint-url "$BACKUP_ENDPOINT" s3api head-object \
    --bucket "$BACKUP_BUCKET" --key "$key" --query ContentLength --output text)
test "$bytes" = "$(wc -c < "$archive" | tr -d ' ')"
printf 'Verified backup %s (%s bytes)\n' "$key" "$bytes"

if [ -n "${DATABASE_VOLUME_BYTES:-}" ]; then
    psql -X -qAt --dbname="$DATABASE_URL" --set=volume_bytes="$DATABASE_VOLUME_BYTES" \
        --file=/usr/local/share/rolewatch/compact-checkpoints.sql
fi
