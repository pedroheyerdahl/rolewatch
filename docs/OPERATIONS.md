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

To enable landing page analytics, add `rolewatch.app` in Umami Cloud and set
`UMAMI_WEBSITE_ID` to the tracking code’s website ID on the Railway web service.
In Umami, use the landing path `/` and the events `invite-cta-clicked` and
`invite-request-submitted` for the funnel. Use `invite-request-submitted` as
the conversion event in the Attribution report.

The web container admits up to 16 concurrent résumé previews, with at most four
per client and a 20-second upload idle timeout. Railway's public HTTP edge
supplies `X-Real-IP` and imposes a five-minute total upload deadline. Keep
direct access to the web container on Railway's private network limited to
trusted services. [Railway public networking limits](https://docs.railway.com/networking/public-networking/specs-and-limits)

Register the web service's HTTPS `/auth/callback` URL in WorkOS and use it as `ROLEWATCH_AUTH_CALLBACK_URL`. Include `email` and `email_verified` in the WorkOS JWT template. [.env.example](../.env.example) points to the issuer and JWKS discovery URL.

In WorkOS, enable **Authentication → Features → Sign-up** so invitees can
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

Invite-only is the default. Set `ROLEWATCH_ADMIN_SUBJECT` on the API to the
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

When ready for limited signup:

1. While signup is closed, set
   `ROLEWATCH_OPENAI_DAILY_CALL_LIMIT` and `ROLEWATCH_EXA_DAILY_CALL_LIMIT`
   to the same positive values on the API and worker.
2. Confirm each enabled sign-in method returns a verified email claim. Set
   `ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES` to the same positive
   value on the web, API, and worker. The cap includes existing workspaces.
   Test with a fresh account in staging before turning it on in production.
3. Clear `ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES` on all three services to return
   to invitations. People who already joined can still sign in.

The standard screening allowance is 2,500 model calls per workspace per UTC
day. A job can use more than one call. To give the admin workspace a higher
allowance, set the same `ROLEWATCH_ADMIN_SUBJECT` and
`ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT` on both the API and worker, for
example `ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT=10000`. The worker checks
deferred screening against the new allowance at startup. The optional
provider limits below also apply when configured.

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
since metering began. Jev replays use the operator's Gateway key and run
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
environment.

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

On the Railway API service, set **Pre-deploy Command** to
`python -m rolewatch.pilot migrate` and **Pre-deploy Timeout** to 120 seconds.
If the first deployment ran without the command, redeploy with it enabled.
Check the migration log, API health, a signed-in workspace, and the worker.
The hosted worker waits for the pilot control schema before dispatching work.
Run the same command before starting a local WorkOS API. Plain Compose
initializes its own database.

The hosted API starts only when every workspace is at the current schema version.
Append new files to `CONTROL_MIGRATIONS` or `WORKSPACE_MIGRATIONS` and keep
applied migrations intact. Test upgrades with saved data. Coordinate reader and
writer upgrades before removing tables, columns, or values. [Migration order](../server/rolewatch/store.py)

Version 23 records when new scheduled runs must start collection. Existing runs
retain their history and recovery behavior.

For version 24, stop the previous worker before migrating and start the
updated worker after the upgrade. The new worker processes preference-driven
inbox updates as their own run type. The migration converts existing
preference-driven runs and preserves their assessments and history. It also
adds the workspace revision used to refresh the inbox when results change.
Deploy the updated API and worker before the web service so the inbox can read
the new status and result fields.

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
disposable PostgreSQL 16 container. Use `--require-history` for production
backups with known application history. For a new workspace, omit it to
report what the backup contains even if nobody has applied yet. Record the
archive date and result, then remove the downloaded dump.

Fix schema errors with a forward migration. When restoring production, account
for writes made after the backup.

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
to track checkpoint pruning and retirement of obsolete assessment input.
Autovacuum makes retired input space reusable for new assessments.

Set `DATABASE_VOLUME_BYTES` on the Railway backup service to the allocated
database volume size in bytes. Update this value when resizing the volume.
After verifying each daily backup, the service checks for bloated checkpoint
tables and compacts eligible tables one at a time. It skips busy tables and
defers maintenance when there is insufficient estimated headroom or an old
snapshot. Search for `checkpoint_compaction` in backup logs for reclaimed
bytes or the reason a run deferred compaction.

## Workspaces

To approve the first admin before anyone can reach the Admin page, point
`DATABASE_URL` to the pilot database and run this command.

```sh
python -m rolewatch.pilot allow person@example.com
```
