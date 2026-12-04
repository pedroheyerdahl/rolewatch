#!/bin/sh
set -eu

require_history=false
if [ "${1:-}" = --require-history ]; then
    require_history=true
    shift
fi
if [ "$#" -ne 1 ] || [ ! -r "$1" ]; then
    printf 'Usage: sh %s [--require-history] path/to/rolewatch.dump\n' "$0" >&2
    exit 2
fi

docker_context=$(docker context show)
docker_endpoint=$(docker context inspect "$docker_context" --format '{{.Endpoints.docker.Host}}')
case "$docker_endpoint" in
    unix:///*) ;;
    *)
        printf 'Restore verification requires a local Docker Unix socket\n' >&2
        exit 2
        ;;
esac
if [ ! -S "${docker_endpoint#unix://}" ]; then
    printf 'The selected local Docker socket is unavailable\n' >&2
    exit 2
fi
unset DOCKER_CONTEXT DOCKER_HOST

docker_local() {
    docker --host "$docker_endpoint" "$@"
}

container=$(docker_local run -d --rm --network none -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16-bookworm)
trap 'docker_local stop "$container" >/dev/null || exit 1' EXIT
trap 'exit 1' HUP INT TERM

attempt=0
until docker_local exec "$container" pg_isready -q -h 127.0.0.1 -U postgres; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 30 ]; then
        printf 'Disposable PostgreSQL did not start\n' >&2
        exit 1
    fi
    sleep 1
done

if ! docker_local exec -i "$container" pg_restore -U postgres -d postgres \
    --exit-on-error --no-owner --no-privileges < "$1" 2>/dev/null; then
    printf 'Restoring the backup into disposable PostgreSQL failed\n' >&2
    exit 1
fi
printf 'Restored backup into disposable PostgreSQL\n'

verified=$(docker_local exec -i "$container" psql -X -qAt -U postgres -v ON_ERROR_STOP=1 <<'SQL'
CREATE TEMP TABLE restore_checks (has_posting boolean, has_history boolean);
SELECT format(
    'INSERT INTO restore_checks
     SELECT EXISTS (SELECT FROM %1$I.jobs),
            EXISTS (SELECT FROM %1$I.jobs j JOIN %1$I.application_events e ON e.job_id=j.id)',
    'rw_' || replace(id::text, '-', ''))
FROM rolewatch_control.workspaces
\gexec
SELECT CASE
    WHEN bool_or(has_history) THEN 'history'
    WHEN bool_or(has_posting) THEN 'posting'
    WHEN count(*) > 0 THEN 'workspace'
    ELSE 'empty'
END FROM restore_checks;
SQL
)
case "$verified" in
    history) printf 'Verified a workspace, a posting, and its application history\n' ;;
    posting) printf 'Verified a workspace and a posting. The backup contains no matching application history.\n' ;;
    workspace) printf 'Verified a workspace. The backup contains no postings to verify.\n' ;;
    empty) printf 'The backup contains no registered workspaces to verify\n' ;;
esac
if [ "$require_history" = true ] && [ "$verified" != history ]; then
    printf 'Expected to verify application history in this backup\n' >&2
    exit 1
fi
