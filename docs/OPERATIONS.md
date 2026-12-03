# Rolewatch operations

Run hosted operator commands inside the Railway environment.

## Hosted setup

| Services | Settings |
| --- | --- |
| Web, API, worker | `ROLEWATCH_AUTH_MODE=workos` |
| API, worker | `DATABASE_URL` pointing to the same dedicated PostgreSQL database |
| API, worker | `OPENAI_API_KEY` required for the worker and model-backed API features |
| Worker | `EXA_API_KEY` for broader discovery and employer page verification |
| Worker | Optional `ROLEWATCH_JEV_SHADOW=1` to capture samples for Jev replay |
| Web | `API_ORIGIN` pointing to FastAPI, `ROLEWATCH_AUTH_CALLBACK_URL`, and a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters |
| Web, API | `WORKOS_CLIENT_ID` and `WORKOS_ISSUER` |
| API | `WORKOS_JWKS_URL` |

Register the web service's HTTPS `/auth/callback` URL in WorkOS and use it as `ROLEWATCH_AUTH_CALLBACK_URL`. Include `email` and `email_verified` in the WorkOS JWT template. [.env.example](../.env.example) points to the issuer and JWKS discovery URL.

Models and discovery budgets live in [Rolewatch config](../server/rolewatch/config.py). Users set automatic searches in **Settings → Schedule**.

Before upgrading an installation that uses `ROLEWATCH_SEARCH_TIMES`, save those times in **Settings → Schedule** for each workspace that should keep running automatically. Workspaces without a saved schedule start paused after the upgrade.

### Review Jev shadow comparisons

Set `ROLEWATCH_JEV_SHADOW=1` on the worker or in the local Compose `.env`.
When the current filter evaluates unseen titles, the worker saves up to 32 titles
sampled across the batch, the current decisions, and the Search Brief in the
workspace's run record. The current filter decides which openings enter the inbox.

Once a run finishes collecting, set `AI_GATEWAY_API_KEY` for the replay command.
The command sends that run's saved samples and Search Briefs to Vercel AI Gateway.
Run locally with Compose or in the hosted worker environment, respectively.

```sh
docker compose run --rm --no-deps -e AI_GATEWAY_API_KEY worker python -m rolewatch.jev RUN_ID
python -m rolewatch.jev RUN_ID --workspace WORKSPACE_ID
```

The JSON report compares only the saved samples. Review `jev_only` first for
titles Jev would have dropped. A provider error appears under `reason` in the
report. Run the command again with the same run ID to retry the same sample.

Use the same replay command with `--postings` to compare location screening using
up to eight assessed postings with saved structured evidence. The report shows
where Jev and the saved assessment disagree about an explicit location conflict.
The replay sends published posting evidence and the candidate's residence country.
It excludes resolved location decisions that cite an external research page.

## Schema upgrades and backfills

On the Railway API service, set **Pre-deploy Command** to
`python -m rolewatch.pilot migrate` and **Pre-deploy Timeout** to 120 seconds.
If the first deployment ran without the command, redeploy with it enabled.
Check the migration log, API health, a signed-in workspace, and the worker.
Run the same command before starting a local WorkOS API. Plain Compose
initializes its own database.

Version 4 is the workspace baseline. Existing workspaces at version 4 or newer
upgrade in place. For version 5, merge into `main` and let Railway run the
API's pre-deploy migration after CI. The existing schedule column stays in
upgraded databases so the running API and worker can finish during rollout.
The new worker waits for the workspace upgrade. The database rejects saves
with retired employer regions during rollout. Version 5 pauses retired
schedule types. Re-enter any affected pay or employer location preferences
in Settings.

For version 7, stop the previous worker before the API migrates the database.
The migration removes demo fixtures and the importer's known-opening list.
Verify `OPENAI_API_KEY` is set on both services before restarting the worker.

Version 9 adds the saved assessment used while a recheck is pending or fails.
The migration uses the most recent result for jobs already awaiting a recheck.
After the upgrade, Rolewatch remembers the result that was active when it queued
the new version and records whether cancelled searches finished collection.

Version 10 adds the preferred-company search counter to the workspace's daily
usage records. Existing screening counts carry forward.

Append migrations to `WORKSPACE_MIGRATIONS` in `store.py` and keep applied files
intact. Test upgrades with saved data. Coordinate reader and writer upgrades
before removing tables, columns, or values.

Run backfills over personal Railway SSH on the deployed worker. Confirm the
environment and workspace, preview the scope, and verify the result. Make runs
resumable. For releases that depend on a backfill, document when it runs and how
existing records behave until then.

## Backups and recovery

Railway uploads rotating daily PostgreSQL backups. Before changing or removing
important data, check the latest upload and use
`pg_restore --exit-on-error --no-owner --no-privileges` to restore it into a
disposable PostgreSQL database outside production. Verify a workspace, a known
posting, and its application history. Remove the test database and record
the archive date and outcome.

Fix schema errors with a forward migration. When restoring production, account
for writes made after the backup.

## Workspaces

To approve an email, point `DATABASE_URL` to the pilot database and run the following command.

```sh
python -m rolewatch.pilot allow person@example.com
```
