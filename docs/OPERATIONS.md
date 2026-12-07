# Rolewatch operations

Run hosted application commands inside the Railway environment.

## Hosted setup

| Services | Settings |
| --- | --- |
| Web, API, worker | `ROLEWATCH_AUTH_MODE=workos` |
| API, worker, backup | `DATABASE_URL` pointing to the same dedicated PostgreSQL database |
| API, worker | `OPENAI_API_KEY` required for the worker and model-backed API features |
| Worker | `EXA_API_KEY` for broader discovery and employer page verification |
| Worker | Optional [Jev shadow sampling](#review-jev-shadow-comparisons) |
| Web | `API_ORIGIN` pointing to FastAPI, a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters, and `WORKOS_API_KEY` for email signup and verification |
| Web, API | `ROLEWATCH_AUTH_CALLBACK_URL`, `WORKOS_CLIENT_ID`, and `WORKOS_ISSUER` |
| API | `WORKOS_JWKS_URL`, plus `RESEND_API_KEY` and `ROLEWATCH_INVITE_FROM_EMAIL` for invitation emails |
| Worker | `ROLEWATCH_ADMIN_SUBJECT`, `ROLEWATCH_AUTH_CALLBACK_URL`, `RESEND_API_KEY`, and `ROLEWATCH_INVITE_FROM_EMAIL` for invite request alerts. Use the same values as the API. |
| Backup | `BACKUP_BUCKET` and `BACKUP_ENDPOINT` for the S3-compatible bucket name and endpoint URL. Set `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for a credential that can upload and read objects under `rolewatch/` in that bucket. |

On Railway, the API and worker refuse to start without `ROLEWATCH_AUTH_MODE=workos`.
Use separate database volumes for WorkOS and local Compose. If you are setting
up WorkOS after using Rolewatch locally, keep the local volume and point WorkOS
at a separate database.

To enable landing page analytics, add `rolewatch.app` in Umami Cloud and set
`UMAMI_WEBSITE_ID` to the tracking code’s website ID on the Railway web service.
For invite-only signup, use the landing path `/` in Umami and the events `invite-cta-clicked` and
`invite-request-submitted` for the funnel. Use `invite-request-submitted` as
the conversion event in the Attribution report.
For open signup, use `signup-cta-clicked` and `signup-completed`. The completion
event counts a newly created workspace after sign-in succeeds and carries the
campaign tags from the landing signup click.

The web container admits up to 16 concurrent résumé previews, with at most four
per client and a 20-second upload idle timeout. Railway's public HTTP edge
supplies `X-Real-IP` and imposes a five-minute total upload deadline. Keep
direct access to the web container on Railway's private network limited to
trusted services. Keep FastAPI on the private network. Onboarding's per-client
limits use a keyed digest of the edge address that the web service sends to
FastAPI. [Railway public networking limits](https://docs.railway.com/networking/public-networking/specs-and-limits)

Register the web service's HTTPS `/auth/callback` URL in WorkOS and use it as `ROLEWATCH_AUTH_CALLBACK_URL`. Include `email` and `email_verified` in the WorkOS JWT template. [.env.example](../.env.example) points to the issuer and JWKS discovery URL.

In WorkOS, enable **Authentication → Features → Sign-up** so new users can
create their accounts. In invite-only mode, Rolewatch creates workspaces only
for approved email addresses.

Under **Authentication → Methods**, enable **Email + Password** and keep WorkOS
verification emails enabled. New password users confirm their password on
Rolewatch before it creates a workspace. Hosted AuthKit can still sign in
existing workspace members and handle social sign-in challenges.
If no organization uses enterprise SSO,
disable **Enterprise SSO in AuthKit** to remove **Continue with SSO** from the
hosted page used for email sign-in.

Under **Authentication → Providers**, configure [Google](https://workos.com/docs/integrations/google-oauth),
[Microsoft](https://workos.com/docs/integrations/microsoft-oauth),
[LinkedIn](https://workos.com/docs/integrations/linkedin-oauth), or
[Apple](https://workos.com/docs/integrations/apple) as needed. Set
`ROLEWATCH_SOCIAL_PROVIDERS` on the web service to the comma-separated list of
configured providers to show as direct buttons. The default is `google`. An
empty value hides those buttons on Rolewatch. For email-and-password-only access,
disable social providers and other sign-in methods in WorkOS as well.
Social sign-in starts with the chosen provider and falls back to hosted AuthKit
if WorkOS cannot complete the direct exchange. In invite-only mode, Apple users
should share the email address on their invitation because Apple’s private relay
address will differ from the invited address.

For branded invitation emails, verify a [sending domain in Resend](https://resend.com/docs/dashboard/domains/introduction).
Set `ROLEWATCH_INVITE_FROM_EMAIL` to a bare address on that domain and put a
Resend sending key on the API. **Accept invite** opens Rolewatch’s entry page
on the same host as the configured callback. Rolewatch creates the workspace
after WorkOS returns the verified invited address.

Models and discovery budgets live in [Rolewatch config](../server/rolewatch/config.py). Users set automatic searches in **Settings → Schedule**.

### Pilot access and usage

Verified accounts can sign up by default. To require an invitation, set
`ROLEWATCH_INVITE_ONLY=true` on the Railway web, API, and worker services. Set it
to `false` or remove it on all three services to reopen signup.
People who already joined can sign in in either mode. **Pilot Admin** shows the
current mode under **Workspaces**.

In open signup, **Find my matches** looks for verified listings on public
employer feeds. Résumé extraction and preview ranking have separate shares of
the configured daily OpenAI limit, with ceilings of 20 and 100 calls per UTC
day respectively. When ranking is unavailable, the preview uses literal title
matches. Each client can attempt three résumé uploads per UTC day and twelve
preview searches per UTC hour. Search previews expire after one day, and the worker clears expired
previews and their résumé drafts during its periodic maintenance. After
verification, Rolewatch moves the draft into the new profile and adds the
postings to the inbox, where regular screening continues.

Set `ROLEWATCH_ADMIN_SUBJECT` on the API to the
operator's immutable WorkOS user ID (`user_…`). Sign in to a registered workspace
and open **Admin** from the workspace menu to review requests and invite users.
With Resend configured on the worker, Rolewatch emails the admin's verified
address when a new request enters the review queue. The worker retries failed
deliveries every five minutes while the request is pending. Requests appear in
**Admin** as soon as they are saved.
Approve the email address the recipient will sign in with. Canceling a pending
invitation revokes the approval and returns the original request to the review
queue, if there was one. When the pilot is full, Rolewatch saves the approval
and you can send the email when a slot opens.

For launch links, tag the homepage or guide with `utm_source`. Rolewatch
recognizes `linkedin`, `reddit`, `newsletter`, `community`, `google`, `bing`,
`chatgpt.com`, and `google_ads`. The guide uses `guide` for untagged visits.
Admin shows the first known source on the request and pending invitation.
Rolewatch saves that source when the person joins.

The API checks the verified subject on every admin request. Blocking or
unblocking a workspace requires a reason and records the admin and timestamp.
A block denies workspace access and stops new paid requests. Requests already
reserved may finish. Unblocking restores access and allows queued work to resume.

Before opening signup, set matching positive values for
`ROLEWATCH_OPENAI_DAILY_CALL_LIMIT` and `ROLEWATCH_EXA_DAILY_CALL_LIMIT` on the
API and worker. Both services check these limits at startup. To cap total
workspaces in either mode, set
`ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES` to the same positive value on the API and
worker. The cap includes existing workspaces and also requires both provider
limits.

The standard screening allowance is 2,500 model calls per workspace per UTC
day. A job can use more than one call. To give the admin workspace a higher
allowance, set the same `ROLEWATCH_ADMIN_SUBJECT` and
`ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT` on both the API and worker, for
example `ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT=10000`. The worker checks
deferred screening against the new allowance at startup.

Each run can make up to 250 screening calls per UTC day for jobs with an earlier
screening result, including follow-ups and retries. Pending rechecks resume
automatically after midnight UTC, and new searches can continue while a run is waiting.

Each workspace has a **$2.50 lifetime provider budget** across OpenAI and Exa.
The workspace with the configured `ROLEWATCH_ADMIN_SUBJECT` and the local
workspace are exempt. Rolewatch counts historical recorded estimates and uses
conservative standard pricing to estimate older OpenAI costs from token totals
where a cost is missing. It reserves budget before each request using the
selected model's rates and settles against reported usage. Finished requests
without a usage report count at their reserved cost. Screening retries a limited
number of times when in-flight requests tie up the remaining budget. Requests
that would exceed the budget stop before the provider call. Saved jobs and
account data remain available.

Each provider limit counts request attempts across all workspaces on that UTC
day. The per-workspace share divides the limit by the greater of registered
workspaces or the open signup cap, rounds down, and allows at least one call
while global capacity remains. Size both limits for a usable share per workspace.
An Exa Contents request may include multiple pages. These limits cap calls,
not the provider bill. At the OpenAI limit, queued screening waits until the
next UTC day. Provider limits can leave discovery results partial.

Admin counts current applications and searches. Workspace details show the
latest search’s status and creation time. Last active updates on sign-in or
successful user writes.
Old workspaces can have unknown signup dates. OpenAI tokens and Exa's
[estimated costs](https://exa.ai/docs/reference/search) reflect usage reported
since metering began. Worker usage events include input tokens, output tokens,
and estimated OpenAI cost by run when rate and usage metadata are available.
Jev replays use the operator's Gateway key and run
outside this ledger.

### Review Jev shadow comparisons

Set `ROLEWATCH_JEV_SHADOW=1` on the worker or in the local Compose `.env` to
capture samples from live title screening. Once the run finishes collecting,
export `AI_GATEWAY_API_KEY` in the shell that runs the replay. Title replay
sends the saved Search Brief and sampled titles to Vercel AI Gateway and can
include job descriptions with `--title-details`. Full screening replay with
`--postings` sends up to eight saved postings and their screening criteria,
declared languages, and declared missing skills. The live workflow also uses
résumé facts and can research unresolved eligibility.

Run the first command locally with Compose or the second in the hosted worker
environment. When the database has exactly one workspace, Jev selects it automatically.

```sh
docker compose run --rm --no-deps -e AI_GATEWAY_API_KEY worker python -m rolewatch.jev RUN_ID
python -m rolewatch.jev RUN_ID --workspace WORKSPACE_ID
```

For each board in the title replay report, check `reason` first. A non-null
value means the comparison failed and `jev_only` will be empty. When `reason`
is null, `jev_only` lists titles Jev would have dropped and the live filter kept.
The full screening report shows decision fields and verified public posting
quotes. Replay leaves application queues untouched.
[Replay implementation](../server/rolewatch/jev.py)

## Schema upgrades and backfills

For ordinary upgrades, Railway runs `python -m rolewatch.pilot migrate` as the
API pre-deploy command with a 120-second timeout. Compose runs it through the
`migrate` service. The API and worker check the shared schema version at startup.
Append migrations to `MIGRATIONS` and keep applied migrations intact. Test
upgrades with saved data. [Migration order](../server/rolewatch/store.py)

### Deploying shared workspace storage

1. Confirm the database is on `rolewatch-workspace-schema-v26` (control version
   7, workspace version 26). For an older database, run that tagged release's
   migration first. With the configured Railway database login, check its
   privileges in the actual target database.

   ```sql
   SHOW server_version;
   SELECT current_user AS login, rolsuper, rolcreaterole, rolbypassrls
   FROM pg_roles WHERE rolname=current_user;
   ```

   Use PostgreSQL 16 or later. The migration login must own the existing Rolewatch
   tables and be able to create and grant the `rolewatch_workspace` role. Compose logs in as a
   superuser. The API and worker assume the restricted role inside workspace
   transactions even when the login can bypass row-level security.
2. Before scheduling downtime, check the live workspace count and lock settings.
   Count blocked workspaces too. Budget roughly 280 PostgreSQL lock entries per
   workspace when sizing the rehearsal, even for empty workspaces. The migration
   holds locks until commit so the entire upgrade can roll back together.
   `max_locks_per_transaction` sizes a shared pool that also depends on
   connection and prepared transaction limits.

   ```sql
   SHOW max_locks_per_transaction;
   SHOW max_connections;
   SHOW max_prepared_transactions;
   SELECT count(*) AS registered_workspaces FROM rolewatch_control.workspaces;
   ```

   Rehearse on a restored copy with the target PostgreSQL major version and
   lock settings. If the rehearsal exhausts shared lock memory, increase
   `max_locks_per_transaction` on the rehearsal instance and restart that
   instance. Repeat the rehearsal before taking the app offline. Apply the
   validated settings to the target database and confirm the active values
   with `SHOW` before starting consolidation.
   Record how long the migration takes and the peak space needed for both sets
   of tables, indexes, and WAL.
   [PostgreSQL lock settings](https://www.postgresql.org/docs/16/runtime-config-locks.html)
3. Pause Railway autodeploys and take the web service out of service. Let active
   requests and provider calls settle. Stop every replica of the API and worker
   and any operator commands that can write to the database. On Compose, stop
   `web`, then `api` and `worker`, and leave the database volume in place. Take
   a pre-upgrade backup and verify it with the restore script from the tagged
   release. Keep the verified backup outside daily rotation. It also retains
   any retired evaluation samples removed by consolidation. Review the
   rehearsal's per-workspace counts before running against the live database.
4. Run the shared-storage release image's `python -m rolewatch.pilot migrate` with the target
   database environment and retain its output. On Compose, run
   `docker compose build api` and then `docker compose run --rm migrate`.
   On Railway, run a temporary service from the same server build in the
   target environment. Give it the API's database and auth mode settings,
   set the migration as its start command, and set the restart policy to
   **Never**. Leave its pre-deploy command and health check empty. This gives
   the migration the maintenance window outside the API's 120-second limit.
   Consolidation disables the 60-second statement timeout for its transaction.
   The lock timeout still surfaces a database session holding a conflicting lock.
   [Start command](https://docs.railway.com/deployments/start-command)
   [Restart policy](https://docs.railway.com/deployments/restart-policy)
5. Confirm the migration log has a `Verified row counts` line for each
   registered workspace. The migration locks the source tables and compares
   exact counts for every source and destination table in each workspace
   before it drops any old schema. A mismatch aborts the transaction. Confirm
   `Applied 1 database migrations` and shared ledger version 8 after commit.
   On an interrupted attempt, rerun the same command with services still
   stopped. A committed migration is a no-op on rerun.
6. Reconcile abandoned provider reservations if any remain. Start the new API
   and worker, check API health, and confirm the worker's recovery and heartbeat.
   Check a workspace's inbox, applications, and searches before bringing the web
   service back online. Deploy the updated backup service before the next
   scheduled dump and verify its first shared-schema archive. Restore the
   ordinary Railway pre-deploy command and autodeploys after the rollout.

Queued scheduled runs that missed their start minute expire under the usual
schedule rules. Interrupted collection resumes from saved source receipts.
Interrupted assessments retry if they have attempts left and may repeat provider
calls from their last attempt. An assessment interrupted on its final attempt
is marked failed. Paused screening and unanswered reviews keep their state.

Keep the old API and worker stopped. Their existing schema-version checks
reject the shared schema. If rolling back after commit, restore the verified
pre-upgrade backup before starting the previous release.

### Deploying run steps (schema version 9)

Confirm the shared schema ledger is at version 8 before starting. For a
database on the schema-per-workspace release, follow the
[shared storage procedure](#deploying-shared-workspace-storage) with the
build from [PR #277](https://github.com/pedroheyerdahl/rolewatch/pull/277) first.

1. Rehearse the upgrade on a restored version 8 backup. Confirm the migration
   finishes within the maintenance window and that completed and interrupted
   searches show the expected counts and failures after the upgrade.
2. Pause Railway autodeploys and take the web service out of service. Let
   active requests and provider calls settle if possible. Stop every API and
   worker replica and any operator commands that write to the database. On
   Compose, stop `web`, `api`, and `worker`, keeping the database volume.
   Take and verify a pre-upgrade backup before migrating.
3. With both services stopped, run the new server build's
   `python -m rolewatch.pilot migrate` against the target database. On Compose,
   run `docker compose build api` followed by `docker compose run --rm migrate`.
   On Railway, use a one-off service with the API's database and auth settings
   and restart policy **Never**. Confirm the log reports the number of verified
   backfilled run steps and that the shared migration ledger is at version 9.
   The migration copies the steps in order and removes the old column in a
   single transaction. Rerunning after a committed upgrade applies zero migrations.
4. Reconcile any abandoned provider reservations as described below. Start the
   new API and worker, check API health and the worker heartbeat, then check
   Search runs and the inbox before restoring web traffic and autodeploys.

The worker requeues interrupted collection and uses the backfilled steps to
skip finished boards and discovery steps. A board with committed posting
batches and no saved step is read again. An Exa search interrupted during its
provider call keeps its debit and appears as a failed check on the resumed run.
Queued scheduled runs that missed their start minute expire under the usual rules. Interrupted assessments retry
from their saved input if attempts remain and may repeat provider calls.
Interruption on the final attempt marks the assessment failed. Paused screening
and unanswered reviews keep their state.

Keep the previous API and worker stopped during migration. Their existing
schema-version checks reject version 9 on startup. To roll back after migration
commits, restore the verified pre-upgrade backup before starting the previous
release.

#### Recover provider reservations after a forced stop

With all API replicas, workers, and operator commands that use the database
stopped, inspect the remaining reservations. The database commits a reservation
before the provider call and settles it when the call returns. An interrupted
call may still be billed.

```sql
SELECT workspace_id, day, provider, reserved_dollars
FROM rolewatch_control.provider_usage
WHERE reserved_dollars > 0;
```

After confirming every returned reservation is abandoned, move those amounts
to unreported cost in one transaction. This keeps the lifetime budget
conservative and releases the holds. Daily call counts stay recorded.

```sql
UPDATE rolewatch_control.provider_usage
SET unreported_dollars = unreported_dollars + reserved_dollars,
    reserved_dollars = 0
WHERE reserved_dollars > 0;
```

## Backfills

Run backfills over personal Railway SSH on the deployed worker. Confirm the
environment and workspace, preview the scope, and verify the result. Make runs
resumable. For releases that depend on a backfill, document when it runs and how
existing records behave until then.

## Backups and recovery

Create a separate Railway service with root directory `/ops/backup` so it builds
the [backup Dockerfile](../ops/backup/Dockerfile). Leave the start command at its
image default and configure the backup settings listed under [Hosted setup](#hosted-setup).
The backup script uses virtual-hosted bucket URLs and the `auto` region. Set a daily
[Railway cron schedule](https://docs.railway.com/cron-jobs) in UTC, such as
`0 3 * * *` for 03:00 UTC.

The service rotates through seven PostgreSQL dumps, one per day of the week in
UTC. Use its `Verified backup` log to confirm the latest upload and check for
backups older than 26 hours. Each month and before changing or removing important
data, download the latest verified dump to a private temporary directory and run
`sh ops/backup/verify-restore.sh --require-history /path/to/rolewatch.dump`.
The command requires a local Docker Unix socket and restores into an isolated,
disposable PostgreSQL 16 container. It checks a read and write under the
restored workspace role. Use `--require-history` for production
backups with known application history. For a new workspace, omit it to
report what the backup contains even if nobody has applied yet. Record the
archive date and result, then remove the downloaded dump.

For a production restore onto a new PostgreSQL cluster, create the
`rolewatch_workspace` role and grant membership to the application login as
the database administrator. Substitute the actual login for `rolewatch_app`.

```sql
CREATE ROLE rolewatch_workspace NOLOGIN;
GRANT rolewatch_workspace TO rolewatch_app WITH INHERIT FALSE, SET TRUE;
```

Load the archive with `pg_restore --no-owner` as the application login so it
owns the restored objects. Keep the archived object grants enabled. Before
starting the API and worker, verify an application transaction can switch to
`rolewatch_workspace` and read and write in a workspace. Account for writes
made after the backup.

## Database maintenance

Watch the production `db-volume` chart in Railway and investigate when usage
reaches 75% of capacity. Each week, run the report from the repository root in
an environment with `psql` installed and network access to the database used by
the API. Set `DATABASE_URL` to an operator connection URL with permission to
list WAL files.

```sh
psql -X -qAt -d "$DATABASE_URL" -f ops/database-health.sql
```

Compare volume usage, WAL bytes, and the largest table sizes with last week.
The report groups workspace tables by name and includes indexes, TOAST,
estimated dead rows, the oldest and newest recorded autovacuum, and the number
of tables with no recorded autovacuum. Use [worker heartbeats](OBSERVABILITY.md)
to track retirement of obsolete assessment input.
Autovacuum makes retired input space reusable for new assessments.

## Workspaces

To approve the first admin before anyone can reach the Admin page, point
`DATABASE_URL` to the pilot database and run this command. Upgrade an
existing pilot database before running it with a new release.

```sh
python -m rolewatch.pilot allow person@example.com
```
