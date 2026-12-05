# Rolewatch operations

Run hosted application commands inside the Railway environment.

## Hosted setup

| Services | Settings |
| --- | --- |
| Web, API, worker | `ROLEWATCH_AUTH_MODE=workos` |
| API, worker, backup | `DATABASE_URL` pointing to the same dedicated PostgreSQL database |
| API, worker | `OPENAI_API_KEY` required for the worker and model-backed API features |
| Worker | `EXA_API_KEY` for broader discovery and employer page verification |
| Worker | Optional `ROLEWATCH_JEV_SHADOW=1` to capture samples for Jev replay |
| Web | `API_ORIGIN` pointing to FastAPI, a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters, and `WORKOS_API_KEY` for email signup and verification |
| Web, API | `ROLEWATCH_AUTH_CALLBACK_URL`, `WORKOS_CLIENT_ID`, and `WORKOS_ISSUER` |
| API | `WORKOS_JWKS_URL`, plus `RESEND_API_KEY` and `ROLEWATCH_INVITE_FROM_EMAIL` for invitation emails |
| Backup | `BACKUP_BUCKET` and `BACKUP_ENDPOINT` for the S3-compatible bucket name and endpoint URL. Set `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for a credential that can upload and read objects under `rolewatch/` in that bucket. |

On Railway, the API and worker refuse to start without `ROLEWATCH_AUTH_MODE=workos`.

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

Deploy the API before the web service when introducing this signup flow.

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

The standard screening allowance is 2,500 model calls per workspace per UTC
day. A job can use more than one call. To give the admin workspace a higher
allowance, set the same `ROLEWATCH_ADMIN_SUBJECT` and
`ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT` on both the API and worker, for
example `ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT=10000`. The worker checks
deferred screening against the new allowance at startup. The optional
provider limits below also apply when configured.

The hosted API saves screening pauses while the worker is offline. If you roll
back to a worker that predates pause support, first restore an API version that
checks for a compatible worker. Stop the current worker, then resume or cancel
any manually paused runs before starting the older worker.

### Pilot access and usage

Invite-only is the default. Set `ROLEWATCH_ADMIN_SUBJECT` on the API to the
operator's immutable WorkOS user ID (`user_…`). After signing in to a
registered workspace, choose **Admin** in the workspace menu. Select **Invite
user**, enter the email address the recipient will sign in with, then select **Approve and
email**. The recipient appears under **Pending invitations** until they first
sign in. Use **Send email** for an earlier approval or a failed first send, and
**Resend email** for a pending invitation that was already emailed.
**Cancel invite** revokes the pending approval and returns any original
request to the review queue. When the pilot is full, Rolewatch saves the
approval. You can send the email when a slot opens. For
a blocked account, **View workspace** takes you to the existing access controls.
In invite-only mode, visitors can request an invite from the homepage or the sign-in page.
Review their email addresses in **Admin → Invite requests**. Select **Invite**
to open the same invitation dialog with the address filled in. Select
**Decline** to remove a request without granting access or sending an email.

For launch links, tag the homepage or guide with `utm_source`. Rolewatch
recognizes `linkedin`, `reddit`, `newsletter`, `community`, `google`, `bing`,
`chatgpt.com`, and `google_ads`. The guide uses `guide` for untagged visits.
Admin shows the first known source on the request and pending invitation.
Rolewatch saves that source when the person joins. Use the workspace’s
**Searches** count to see whether that person ran a search.

The API checks the verified subject on every admin request. Search by email or
WorkOS ID, open an account, and give a reason to block or unblock it. Each
change records the admin and timestamp. A block denies workspace access and
stops new paid requests. Requests already reserved may finish. Unblocking
restores access and allows queued work to resume.

When ready for limited signup:

1. Run the hosted migration and deploy the updated API and worker. Set
   `ROLEWATCH_OPENAI_DAILY_CALL_LIMIT` and `ROLEWATCH_EXA_DAILY_CALL_LIMIT`
   to the same positive values on both services. Set these values while
   signup is still closed.
2. Confirm each enabled sign-in method returns a verified email claim. Set
   `ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES` to the same positive
   value on the web, API, and worker. The cap includes existing workspaces.
   Test with a fresh account in staging before turning it on in production.
3. Clear `ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES` on all three services to return
   to invitations. People who already joined can still sign in.

Each provider limit counts request attempts across all workspaces on that UTC
day. The per-workspace share divides the limit by the greater of registered
workspaces or the open signup cap, rounds down, and allows at least one call
while global capacity remains. Size both limits for a usable share per workspace.
An Exa Contents request may include multiple pages. These limits cap calls,
not the provider bill. At the OpenAI limit, queued screening waits until the
next UTC day. Provider limits can leave discovery results partial.

The admin page counts current applications and shows the outcomes of the first
and latest searches. Last active updates on sign-in or successful user writes.
Old workspaces can have unknown signup dates. OpenAI tokens and Exa's
[estimated costs](https://exa.ai/docs/reference/search) reflect usage reported
since metering began. Jev replays use the operator's Gateway key and run
outside this ledger.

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

The JSON report compares the saved live decisions with Jev's classification of
each title's likely primary work against the Search Brief. The replay flags a
title only when Jev selects `different_work` with a probability of at least
`conflict_cutoff`. Ambiguous titles remain eligible for reading. Review `jev_only`
first for titles Jev would have dropped. A provider error appears under `reason`.
Retry with the same run ID to use the same sample. Add `--title-details` to
review descriptions for disagreements and for titles both filters kept without
a confident match from Jev. The replay uses descriptions saved with the run
first, then checks public boards for missing ones. Jev also checks the
description for substantial target responsibilities before proposing a drop.
The report counts candidates, reviewed descriptions, and descriptions reused
from the run. When both filters kept a title, a conflict in its description is
listed under `description_review_flags` for full work assessment. Disputed
titles without a matching description stay eligible for reading.

Use the same replay command with `--postings` to compare location screening using
up to eight assessed postings with saved structured evidence. In the same
request Jev checks whether the opening rules out or permits work from the
candidate's country and selects an exact passage for a conflict. The replay
requires at least 0.70 confidence in a conflict, supporting evidence, and no
conflicting indication that the opening allows that country. A title can supply
evidence when it explicitly connects the named place to where someone can work.
The report includes counts by choice and lists disagreements with the saved
assessment, along with the selected evidence for proposed conflicts.
The replay sends published posting evidence, the candidate's residence country,
and the work arrangements saved with the assessment. It omits decisions that
cite an external research page or record a work-arrangement exclusion.
The question treats a time-zone range by itself as unclear hiring geography.

## Schema upgrades and backfills

On the Railway API service, set **Pre-deploy Command** to
`python -m rolewatch.pilot migrate` and **Pre-deploy Timeout** to 120 seconds.
If the first deployment ran without the command, redeploy with it enabled.
Check the migration log, API health, a signed-in workspace, and the worker.
The hosted worker waits for the pilot control schema before dispatching work.
Run the same command before starting a local WorkOS API. Plain Compose
initializes its own database.

Version 4 is the workspace baseline. Existing workspaces at version 4 or newer
upgrade in place.

Version 5 converts saved times from the legacy `search_times` column to a daily
schedule in `America/Sao_Paulo` for profiles without a saved schedule. The column
stays in upgraded databases so the running API and worker can finish during rollout.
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

Version 10 records preferred-company search attempts in daily usage and
Greenhouse pay detail reads on each run. Existing screening counts carry forward.

For version 11, stop the previous worker before migrating and start the updated
worker after the upgrade. The migration corrects saved work-arrangement
exclusions so profile-only edits can reuse them without another model call.

Version 12 rewrites each workspace's jobs table to store location scope and
publication date text for inbox queries. The pre-deploy command commits the
pilot control schema baseline before upgrading workspace tables.

Version 15 records the last successful listing check separately from watched
board membership. Previously inactive sources can show a closed posting after
the next successful check confirms the opening is absent.

For version 16, stop the previous worker before migrating so its queued budget
deferrals are picked up by the backfill. Start the updated worker after the upgrade.

If migration 19 reports pending legacy pay assessments, let the previous worker
finish them before retrying.

Version 21 groups saved ads whose descriptions and hiring terms match. Ads
with edited descriptions can group after screening verifies the equivalent
content. The migration preserves posting IDs and application history. After
deployment, full searches queue older inbox assessments for the revised
comparison and preference checks through the ordinary screening budget.

Version 23 adds a first-collection deadline to new scheduled runs. Existing
runs retain their state because their original trigger was not recorded.

Append migrations to `WORKSPACE_MIGRATIONS` in `store.py` and keep applied files
intact. Test upgrades with saved data. Coordinate reader and writer upgrades
before removing tables, columns, or values.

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
