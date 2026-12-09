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

container=$(docker_local run -d --rm --network none -e POSTGRES_HOST_AUTH_METHOD=trust pgvector/pgvector:0.8.2-pg16)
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

# Database dumps contain object grants. Set up the cluster roles and membership first.
docker_local exec "$container" psql -X -q -U postgres -v ON_ERROR_STOP=1 \
    -c 'CREATE ROLE rolewatch_workspace NOLOGIN' \
    -c 'CREATE ROLE rolewatch_restore LOGIN' \
    -c 'GRANT rolewatch_workspace TO rolewatch_restore WITH INHERIT FALSE, SET TRUE' \
    -c 'CREATE DATABASE rolewatch_restore OWNER rolewatch_restore'

# pgvector needs a superuser to install it. The restore role can use the types,
# but cannot restore the extension owner's comment.
docker_local exec "$container" psql -X -q -U postgres -d rolewatch_restore -v ON_ERROR_STOP=1 \
    -c 'CREATE EXTENSION vector'

if ! docker_local exec -i "$container" pg_restore -U rolewatch_restore -d rolewatch_restore \
    --exit-on-error --no-owner --no-comments < "$1"; then
    printf 'Restoring the backup into disposable PostgreSQL failed\n' >&2
    exit 1
fi
printf 'Restored backup into disposable PostgreSQL\n'

verified=$(docker_local exec -i "$container" psql -X -qAt -U rolewatch_restore -d rolewatch_restore -v ON_ERROR_STOP=1 <<'SQL'
SELECT CASE
    WHEN EXISTS (
        SELECT FROM public.jobs j
        JOIN public.application_events e ON e.workspace_id=j.workspace_id AND e.job_id=j.id
    ) THEN 'history'
    WHEN EXISTS (SELECT FROM public.jobs) THEN 'posting'
    WHEN EXISTS (SELECT FROM rolewatch_control.workspaces) THEN 'workspace'
    ELSE 'empty'
END AS history
\gset

BEGIN;
INSERT INTO rolewatch_control.workspaces (id, auth_subject)
VALUES (gen_random_uuid(), 'restore-check:' || gen_random_uuid()::text)
RETURNING id AS workspace_id
\gset
SET LOCAL ROLE rolewatch_workspace;
SELECT set_config('rolewatch.workspace_id', :'workspace_id', true) AS scope
\gset
INSERT INTO public.jobs (id, title, company, url, current_version, posting)
VALUES ('restore-check', 'Fixture', 'Fixture', 'https://example.test', 'fixture', '{}');
INSERT INTO public.application_events (job_id, status) VALUES ('restore-check', 'Submitted');
SELECT jobs.id FROM public.jobs
JOIN public.application_events e ON e.workspace_id=jobs.workspace_id AND e.job_id=jobs.id
\gset
ROLLBACK;
\echo :history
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

printf 'Verified a workspace read and write under the restored database grants\n'
