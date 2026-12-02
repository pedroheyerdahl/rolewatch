# Rolewatch operations

Run hosted operator commands inside the Railway environment.

## Hosted setup

| Services | Settings |
| --- | --- |
| Web, API, worker | `ROLEWATCH_AUTH_MODE=workos` |
| API, worker | `DATABASE_URL` pointing to the same dedicated PostgreSQL database |
| API, worker | `OPENAI_API_KEY` for AI features |
| API, worker | `ROLEWATCH_ENABLE_SEARCH_AI=1` to enable search suggestions, AI discovery, and automatic screening |
| Worker | `EXA_API_KEY` for broader discovery and employer page verification |
| Web | `API_ORIGIN` pointing to FastAPI, `ROLEWATCH_AUTH_CALLBACK_URL`, and a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters |
| Web, API | `WORKOS_CLIENT_ID` and `WORKOS_ISSUER` |
| API | `WORKOS_JWKS_URL` |

Register the web service's HTTPS `/auth/callback` URL in WorkOS and use it as `ROLEWATCH_AUTH_CALLBACK_URL`. Include `email` and `email_verified` in the WorkOS JWT template. [.env.example](../.env.example) points to the issuer and JWKS discovery URL.

Models, trusted employer domains, and discovery budgets live in [Rolewatch config](../server/rolewatch/config.py). Users set automatic searches in **Settings → Schedule**.

Before upgrading an installation that uses `ROLEWATCH_SEARCH_TIMES`, save those times in **Settings → Schedule** for each workspace that should keep running automatically. Workspaces without a saved schedule start paused after the upgrade. To keep using AI search and screening, set `ROLEWATCH_ENABLE_SEARCH_AI=1` on the API and worker when upgrading.

## Schema upgrades and backfills

On the Railway API service, set **Pre-deploy Command** to
`python -m rolewatch.pilot migrate` and **Pre-deploy Timeout** to 120 seconds.
If the first deployment ran without the command, redeploy with it enabled.
Check the migration log, API health, a signed-in workspace, and the worker.
Run the same command before starting a local WorkOS API. Plain Compose
initializes its own database.

Version 2 is the baseline for stock PostgreSQL. It upgrades workspaces with
version 1 or with no migration ledger and removes the retired embedding cache.
When upgrading from a worker that still uses the cache, stop that worker
before running the pre-deploy migration and start the updated worker after it
succeeds.

Version 3 records explicit board removals and source failure categories. It also
marks previously imported tracker links that point directly to application forms.
Stop the older worker before deploying the new API and restart with the updated
worker after migration. Older workers still refresh boards that a user removes.

Append SQL files to `WORKSPACE_MIGRATIONS` in `store.py` and keep applied files
intact. Test with saved data and both releases creating workspaces. Coordinate
reader and writer upgrades before removing old tables, columns, or values.

Starting with version 1, an older API defers new workspace setup when it
cannot provision the target schema. Existing users can still sign in. The
target commits with the first workspace upgrade, so a failure there leaves
invitations available. Later workspaces commit separately. Rerun to resume a
partial upgrade.

Run backfills over personal Railway SSH on the deployed worker. Confirm the
environment and workspace, preview the scope, and verify the result. Make runs
resumable. For releases that depend on a backfill, document when it runs and how
existing records behave until then.

## Backups and recovery

Railway uploads rotating daily PostgreSQL backups. Before changing or removing
important data, check the latest upload and use
`pg_restore --exit-on-error --no-owner --no-privileges` to restore it into a
disposable PostgreSQL database outside production. Use a database with
pgvector when restoring a backup that includes the retired cache.
Verify a workspace, a known posting, and its application history. Remove the
test database and record the archive date and outcome.

Fix schema errors with a forward migration. When restoring production, account
for writes made after the backup.

## Workspaces

To approve an email, point `DATABASE_URL` to the pilot database and run the following command.

```sh
python -m rolewatch.pilot allow person@example.com
```

To move an existing single-user workspace, restore a backup to a separate
database. Point `DATABASE_URL` to the restored copy and run the following
commands before starting the hosted instance. Use the owner's immutable
WorkOS user ID for `--subject`.

```sh
python -m rolewatch.pilot adopt-owner --expect-database restored_db --subject user_REPLACE_ME
python -m rolewatch.pilot migrate
```
