# Rolewatch operations

Run hosted application commands inside the Railway environment.

## Hosted setup

| Services | Settings |
| --- | --- |
| Web, API, worker | `ROLEWATCH_AUTH_MODE=workos` |
| API, worker, backup | `DATABASE_URL` pointing to the same dedicated PostgreSQL database |
| API, worker | `OPENAI_API_KEY` required for the worker and model-backed API features |
| Worker | `EXA_API_KEY` for broader discovery and employer page verification |
| Worker | `ROLEWATCH_EGRESS_PROXY_URL`, one or more `http://user:password@host:port` proxies with fixed IPs, separated by spaces or newlines. Webshare's `ip:port:username:password` list lines also work. Reads of Workday, iCIMS, Oracle Recruiting, Taleo, and SuccessFactors go through them, because those hosts throttle Railway's shared egress. Each host always uses the same proxy. Each proxy IP paces its own Workday requests (see [Job index crawls](#job-index-crawls)). |
| Worker | `SOURCE_DISCOVERY_DAILY_USD`, the dollars [source discovery](AI_WORKFLOWS.md#512-source-discovery) may spend per UTC day on Exa and OpenAI to add sources to the job index. Unset or `0` stops new discovery from the next check, including the lookup of preferred employers no source covers, so their careers pages are not found until it is set again. To roll back sources it already added, also pause the index sources with origin `discovery`, since crawls read every active source. Keep the shared Exa daily call limit above what the budget buys, about 10 calls per dollar. |
| Worker | `EXTRACTOR_WRITER_DAILY_USD` enables new or replacement extractors. Unset or `0` disables paid generation. [Long-tail index sources](#long-tail-index-sources) |
| Worker | `ROLEWATCH_WORKDAY_FEED=on` imports the [Workday daily file](#workday-daily-file). Unset or `off` leaves it off. |
| Worker | `ROLEWATCH_CRAWL_SCOPES` lists the scopes this worker runs. Unset runs all three. To pause boards, set `ROLEWATCH_CRAWL_SCOPES=slow,workday`. To pause Workday crawls, set `ROLEWATCH_CRAWL_SCOPES=boards,slow`. The worker logs `gc_pause` when a garbage collection stops it for a second or more. |
| Web | `API_ORIGIN` pointing to FastAPI, a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters, and `WORKOS_API_KEY` for email signup and verification |
| Web, API | `ROLEWATCH_AUTH_CALLBACK_URL`, `WORKOS_CLIENT_ID`, and `WORKOS_ISSUER` |
| API | `WORKOS_JWKS_URL`, plus `RESEND_API_KEY` and `ROLEWATCH_INVITE_FROM_EMAIL` for invitation emails |
| Worker | `ROLEWATCH_ADMIN_SUBJECT`, `ROLEWATCH_AUTH_CALLBACK_URL`, `RESEND_API_KEY`, and `ROLEWATCH_INVITE_FROM_EMAIL` for invite request alerts, the first-matches email, and [stop alerts](OBSERVABILITY.md#automatic-stops). The hosted worker refuses to start without them. Use the same values as the API. |
| Backup | `BACKUP_BUCKET` and `BACKUP_ENDPOINT` for the S3-compatible bucket name and endpoint URL. Set `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for a credential that can upload and read objects under `rolewatch/` in that bucket. |

On Railway, the API and worker refuse to start without `ROLEWATCH_AUTH_MODE=workos`.
Use separate database volumes for WorkOS and local Compose. If you are setting
up WorkOS after using Rolewatch locally, keep the local volume and point WorkOS
at a separate database.

To enable landing page analytics, add `rolewatch.app` in Umami Cloud and set
`UMAMI_WEBSITE_ID` to the tracking code’s website ID on the Railway web service.
For invite-only signup, start the Umami funnel with the landing path for the language
you want to measure (`/` for English, `/pt-br` for Brazilian Portuguese, or `/es` for Spanish), followed by
`invite-cta-clicked` and `invite-request-submitted`. Use `invite-request-submitted` as
the conversion event in the Attribution report.
For open signup, use `signup-cta-clicked` and `signup-completed`. The completion
event counts a newly created workspace after sign-in succeeds and carries the
campaign tags from the landing signup click.
For guides, use a viewed page under `/guides/` followed by `guide-signup-clicked`
and `signup-completed`. Both events include the guide edition's path as the
`guide` event property. Filter on `utm_source=google_ads_br` to measure the Brazil
paid Search campaign.

To report verified signups from that campaign to Google Ads, keep Google Ads
auto-tagging enabled and set `GOOGLE_ADS_SIGNUP_DESTINATION` to the signup event's
`send_to` value (`AW-…/…`) on the Railway web service. The tag runs on paid guide
arrivals with a Google click ID and on a separate confirmation page after a new
workspace is created. Verify the event in Tag Assistant before selecting it as
the campaign's bidding goal.

To keep your own and your agents' production visits out of the stats, open
`https://rolewatch.app/?analytics=off` once in each browser profile (`?analytics=on`
undoes it). Umami and Google Ads conversion measurement both honor that choice.

The web container admits up to 16 concurrent résumé previews, with at most four
per client and a 20-second upload idle timeout. Railway's public HTTP edge
supplies `X-Real-IP` and imposes a five-minute total upload deadline. Keep
direct access to the web container on Railway's private network limited to
trusted services. [Railway public networking limits](https://docs.railway.com/networking/public-networking/specs-and-limits)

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

Models and discovery budgets live in [Rolewatch config](../server/rolewatch/config.py). Every active account is matched after each full boards crawl; see [Continuous matching](#continuous-matching-schema-version-47).

Set `INDEX_FACTS_DAILY_USD` on the hosted worker before deploying it. Use `0` to stop new paid description reads while the index continues updating. A batch already reserved still runs and settles. The worker validates the setting before opening database connections. The proposed budget is $15 per UTC day. For a positive budget, the worker key needs Files and Batches read/write access. The worker checks for unread postings every hour, independent of crawls, and submits a location batch when the day's budget has room. It collects finished batches on its one-minute poll and submits more as soon as one completes successfully, keeping up to 12 batches in flight (about 16,000 reads each) while the day's budget has room for their holds; a failed or expired batch waits for the next hourly check. OpenAI queues up to a billion input tokens a day for the reader's model on the Launch tier, about 29 such batches. With a positive budget, idle outcomes log `index_facts_idle` with a reason (`budget_spent`, `nothing_fit`, `cancelled`), and each submission logs `index_location_batch_submitted`. Selection reads the read key stored on each posting version, not the posting text, so it takes seconds and a worker restart costs little. A submit saves the provider's input count for each read as it goes, so a submit cut short by a deploy reuses those counts on the next try. Migration 37 fills the stored key for existing versions in one `UPDATE` of `posting_versions` (a few minutes on production; crawl writes to that table wait for it).

#### Index location backlog

Run from the server environment against the target database to count location
reads due, estimate their cost, and check how many earlier reads can be reused.
With a zero budget, the command reports prospective reuse and skips provider
calls. It still refreshes location keys and crawl coverage in the database, so
use a restore when inspecting the backlog without changing production.

```sh
INDEX_FACTS_DAILY_USD=0 python -m rolewatch.index_crawl facts-backlog
```

### Pilot access and usage

Verified accounts can sign up by default. To require an invitation, set
`ROLEWATCH_INVITE_ONLY=true` on the Railway web, API, and worker services. Set it
to `false` or remove it on all three services to reopen signup.
People who already joined can sign in in either mode. **Admin** shows the
current mode under **Workspaces**.

Set `ROLEWATCH_ADMIN_SUBJECT` on the API to the
operator's immutable WorkOS user ID (`user_…`). Sign in to a registered workspace
and open **Admin** from the workspace menu to review requests and invite users.
With Resend configured on the worker, Rolewatch emails the admin's verified
address when a new request enters the review queue. The worker retries failed
deliveries every five minutes while the request is pending. Requests appear in
**Admin** as soon as they are saved.
Approve the email address the recipient will sign in with. Canceling a pending
invitation revokes the approval and returns the original request to the review
queue, if there was one. When the workspace limit is reached, Rolewatch saves
the approval and you can send the email when a slot opens.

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
worker. The cap includes existing workspaces and also requires the limits for
each enabled provider.
A daily call limit is split evenly across the workspaces (or the signup cap, if higher). The admin
account is never refused for its share, and neither is a re-screen. Their calls still count toward the whole limit, and a re-screen's calls also add to its workspace's own count.

OpenAI calls in the job index workspace use the index's own budgets and crawl
bounds. The shared OpenAI daily limit covers customer workspaces.

The standard screening allowance is 2,500 model calls per workspace per UTC
day. A job can use more than one call. To give the admin workspace a higher
allowance, set the same `ROLEWATCH_ADMIN_SUBJECT` and
`ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT` on both the API and worker, for
example `ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT=10000`. The worker checks
deferred screening against the current allowance on every maintenance pass.

Each run can make up to 250 screening calls per UTC day for jobs with an earlier
screening result, including follow-ups and retries. Pending rechecks resume
automatically after midnight UTC, and new searches can continue while a run is waiting.

Each workspace has a **$2.00 monthly provider budget** across OpenAI, Exa, and Jev,
counted per calendar month in UTC.
The workspace with the configured `ROLEWATCH_ADMIN_SUBJECT` and the local
workspace are exempt. Rolewatch reserves budget before each request using the
selected model's rates and settles against reported usage. Finished requests
without a usage report count at their reserved cost. Screening retries a limited
number of times when in-flight requests tie up the remaining budget. A request
that would exceed the budget stops before the provider call, logs
`paid_limit_reached` with reason `account_monthly` (a stop in the daily digest),
and the account's screening waits until the 1st of the next month. Saved jobs and
account data remain available.

Posting reads that screening saves for every account (the description, the
application form and employer research pages) are billed to the index workspace
under its own daily budget, `SHARED_READS_DAILY_USD` on the worker (default $5),
not to the account that happened to screen the posting first. When that budget
is spent, screening that needs a new read waits until the next UTC day and the
stop alert is sent at once.

Each provider limit counts request attempts across all workspaces on that UTC
day. The per-workspace share divides the limit by the greater of registered
workspaces or the open signup cap, rounds down, and allows at least one call
while global capacity remains. Size each limit for a usable share per workspace.
An Exa Contents request may include multiple pages. These limits cap calls,
not the provider bill. At the OpenAI or Jev limit, queued screening waits until the
next UTC day. Provider limits can leave discovery results partial.

Admin counts current applications and searches. Workspace details show the
latest search’s status and creation time. Last active updates on sign-in or
successful user writes.
Old workspaces can have unknown signup dates. OpenAI tokens and Exa's
[estimated costs](https://exa.ai/docs/reference/search) reflect usage reported
since metering began. Worker usage events include input tokens, output tokens,
and estimated OpenAI cost by run when rate and usage metadata are available.
Only the evaluation judge for search suggestions calls Jev. Evaluation panels use
separate evaluation keys and their own spending caps, and the evaluation report lists
their spend. A call made outside a workspace is not in the provider ledger.

### How screening spends calls

Screening reads facts in order: the job board's own fields, then the application
form, the description, and employer research, and checks the saved settings in
code after each stage. A clear conflict ends screening at that stage; a conflict on
a fact the description also reads (location, pay, employment type, payroll,
headquarters) first waits for the description, which can offer another option or
the candidate's own pay range. Facts read
for a posting version are saved for every workspace and the job index, so each
description is read once and a settings change re-screens with no new read. The pages of the
headquarters search are saved the same way for 30 days, so Exa is searched once per company, not once per posting. The fit step runs last, only for openings that pass every check.

Each workspace saves the replies of the steps that read its profile (the fit step
and its conflict confirmations) by step digest and exact input. A re-screen after
a policy, board-fact or location change, or a profile edit those steps do not
read, reuses the saved reply and runs only the code checks. A reply no re-screen
used for 30 days is deleted.

A daily limit holds the assessment until the next UTC day, and the monthly limit
until the 1st of the next month. A
stage that cannot be read after the worker's last attempt publishes the opening
with that stage's facts marked unread, and the card lists them under Things to
confirm. When billing pauses a run, restore credit; the next index refresh
resumes it.

### Long-tail index sources

Run `python -m rolewatch.pilot migrate` before starting the new API and worker. Keep
`EXTRACTOR_WRITER_DAILY_USD=0` until the private-site evaluation clears its acceptance gate and all workers from
before the extractor release have stopped. A positive budget lets the next scheduled crawl queue eligible discovery
misses. Existing specs continue to read static HTML and JSON with the budget off.

Crawl summaries include `extractor_reads`, `extractor_drifted`, `extractor_specs_accepted` and
`extractor_empty_shells`. The last field counts sites whose static read found an empty page with a script.
Those sources pause and keep their last saved openings. To get the cumulative number of distinct sites,
count distinct `source_id` in `rolewatch_index.crawl_steps` where `error LIKE 'NeedsRendering:%'`.

A drifted read preserves indexed openings. A later read checks any missing opening at its last known detail URL.
The worker can try a replacement spec within the budget. Robots exclusions and a sampled JobPosting page pause the
source immediately. Five consecutive failed reads pause it as well. Skipped generation and exhausted budget do
not consume those attempts.

To roll back, set `EXTRACTOR_WRITER_DAILY_USD=0`, pause sources with kind `extracted`, and drain active crawls
before starting a worker version that predates extractors.

## Schema upgrades and backfills

For ordinary upgrades, Railway runs `python -m rolewatch.pilot migrate` as the
API pre-deploy command with a 120-second timeout. Compose runs it through the
`migrate` service. The API and worker check the shared schema version at startup. The worker starts beside the
API's pre-deploy migration, so it polls for up to 180 seconds until the schema catches up before it gives up.
Append migrations to `MIGRATIONS` and keep applied migrations intact. Test
upgrades with saved data. [Migration order](../server/rolewatch/store.py)

Migration 33 replaces the crawl runs' unique slot with a unique slot and scope. A worker from before it that is idle
between crawls when it commits fails its next crawl queueing and exits, which logs `worker_pass_failed`. The new
worker carries on, so that alert during the deploy needs no action.

Every app connection sets `idle_in_transaction_session_timeout=10min` and `tcp_user_timeout=60s`. A container that
is killed mid-transaction can leave its database session open, still holding locks. The first setting ends a session
left idle in its transaction. The second ends one left streaming rows to the dead container (`state='active'`,
`wait_event='ClientWrite'`) within about a minute. Until Postgres ends such a session, it blocks the crawl and the
next deploy's migration (`LockNotAvailable`). The migration waits only 5 seconds for a lock, so to deploy
sooner, find such sessions in `pg_stat_activity` (`state='idle in transaction'` with an old `state_change`, or
`state='active'` with `wait_event='ClientWrite'` from a client address no container uses). Check
that the container that opened them is gone, end them with `pg_terminate_backend(pid)` as the database owner, and
redeploy the API.

### Changing the screening policy

On Railway, pause autodeploys before merging a policy change. Stop incoming
web traffic, let active provider calls settle, and stop every API and worker
replica from the outgoing release before starting either service on the target
release. Deploy the API and worker from the same commit. Check API health and
the worker heartbeat, then reopen traffic and restore autodeploys.

The worker upgrades actionable queued assessments before any model call. It
keeps the saved posting and profile, and preserves the last visible result while
screening is pending. Facts saved for a posting version stay valid across a policy
change, because each is keyed by the digest of the step that read it. Requests
deferred for budget or in paused runs wait until they can be claimed. The same sequence
applies to rollback. Build the rollback release with the queue guard and the
previous screening policy together. Keep workers stopped if the only rollback
image available predates the guard.

#### Screening funnel deploy (schema version 25)

Schema version 25 removes the old screening route's location column and moves each
screening profile into `screening_profiles`, stored once per workspace and named by
its digest from every assessment. `python -m rolewatch.pilot migrate` prints how many
assessment inputs it moved. The table keeps its old size until it is rewritten:
outside the crawl windows, run `VACUUM FULL assessments` once as the database owner
(it locks the table for a few minutes) to give the space back.

A release that changes screening rules bumps the screening policy. After it is live,
re-screen the open jobs that automatic screening showed in the inbox under an earlier
policy, or excluded on location, by the old route or the funnel, on what employer research read (such as its
headquarters), or on a skill the user lacks, which the funnel only flags. Each gets a new assessment even when its posting and profile are unchanged,
and its saved result stays in effect until that assessment finishes. Count them first,
then queue them:

```sh
python -m rolewatch.pilot rescreen-old-policy
python -m rolewatch.pilot rescreen-old-policy --apply
```

Each usually costs an application form read and a description read, both shared
with every workspace that has the posting, and the fit step for jobs that pass
every check. Employer research and conflict confirmations add calls on a few jobs,
so the printed cost is an estimate, not a bound. Saved
application decisions stay. Remove `ROLEWATCH_SCREENING_ENGINE` from the API and the
worker if it is still set.

### Deploying product feedback (schema version 11)

Pause Railway autodeploys before starting the upgrade. Take web traffic
offline and let active requests and provider calls finish. Stop every old API
and worker replica and other database writers, then take and verify a backup
before running the migration. Run the inspection query in
[Recover provider reservations after a forced stop](#recover-provider-reservations-after-a-forced-stop)
and reconcile only reservations you confirm are abandoned. A running schema-10
API can still pass its health check after migration 11 commits, but it will
reject invitation approvals.

Deploy the API and worker from the same schema-11 release and check API health.
If any workspace is unblocked, wait for a `worker_heartbeat` in the new worker
deployment's logs. With no unblocked workspaces, verify that the new worker
process stays up without startup errors. On Railway, verify that the API is
private and the public edge supplies `X-Real-IP` to the web service. Once these
checks pass, deploy the web service that exposes feedback, reopen traffic, and
restore autodeploys.

Once migration 11 commits, schema-10 API and worker images will fail to start.
Deploy a schema-11-compatible fix to retain feedback and workspace changes
written since the upgrade. If a schema-10 restore is necessary, stop writes
and preserve the post-upgrade data before restoring the older backup.

### Deploying the shared worker queue (schema version 10)

Confirm the database is at schema version 9. Rehearse the migration on a
verified restore and check that saved search steps, assessment results, and
application decisions are present afterward.

1. Pause Railway autodeploys and take web traffic offline. Let active requests
   and provider calls settle where possible. Stop every API and worker replica
   and any operator commands that can write to the database. On Compose, stop
   `web`, `api`, and `worker` and keep the database volume. Take and verify a
   pre-upgrade backup.
2. Reconcile any abandoned provider reservations as described below. Deploy the
   new API manually on Railway so its existing pre-deploy command runs the
   migration before starting the API. On Compose, run `docker compose build api`
   followed by `docker compose run --rm migrate`. The migration aborts if the
   old worker still holds the database ownership lock. Confirm the ledger reaches
   version 10 and review the recovery counts. A retry after a committed upgrade
   applies zero migrations.
3. Start the API if needed and **one worker**. Check API health, the worker
   heartbeat, the inbox, and the admin panel before reopening web traffic and
   restoring autodeploys.

The migration requeues interrupted collection and retains committed progress.
An interrupted source read can be repeated. Assessments with attempts remaining
are requeued with their saved input and attempt count. The migration marks
assessments whose final attempt was interrupted as failed. Paused runs,
saved reviews, and application decisions retain their state. When old runs share
a scheduled slot, the migration preserves all runs and assigns the slot to one.
Pending scheduled runs stay queued until a collection slot opens, including
after a restart.
The worker records slots it observes during their configured minute.

The previous API and worker reject schema version 10 at startup. To roll back
after migration commits, restore the verified pre-upgrade backup before
starting the previous release.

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
to unreported cost in one transaction. This keeps the monthly budget
conservative and releases the holds. Daily call counts stay recorded.

```sql
UPDATE rolewatch_control.provider_usage
SET unreported_dollars = unreported_dollars + reserved_dollars,
    reserved_dollars = 0
WHERE reserved_dollars > 0;
```

## Backfills

Run backfills over personal Railway SSH on the deployed worker. Confirm the
environment and workspace, preview the scope, and verify the result. A backfill
or re-screen that can change what users see runs without writing first and
reports how many jobs would move from hidden to shown and from shown to hidden,
by reason, with examples. The owner approves that report before it applies. On
December 9 the block 7 location backfill showed wrong-location jobs that such a
report would have caught. Make runs
resumable. For releases that depend on a backfill, document when it runs and how
existing records behave until then.

### Job index embedding

The hosted Postgres image must provide pgvector, and the database administrator
must run `CREATE EXTENSION IF NOT EXISTS vector` in the application database
before the first embedding migration. Deploy between the 02:00 and 14:00 São
Paulo crawl slots once the current crawl has cleared.

The worker saves embeddings as `halfvec` for open postings still missing an
embedding for their current version. It checks every hour, independent of
crawls, and runs again at once while a pass embedded some. The worker's
`INDEX_EMBEDDING_DAILY_USD` defaults to `1.00` and resets at midnight UTC. Set it
to `0` to pause embedding. The cap covers reported spend and reserves an upper
bound for requests without reported usage. Each successful batch is committed.
When the cap is reached or OpenAI returns an error, such as a rate limit, the pass
ends, and the next check retries any open postings still missing embeddings.

Check the worker log for `index_embedding_failed` and `index_embedding_deferred`.

Ranking reads an HNSW index on the embeddings and an index from an embedded
text to its posting versions. Before each embedding pass the worker builds
either one that is missing, `CONCURRENTLY` so crawls keep writing, and rebuilds
one an interrupted build left invalid. The first build over the hosted index
takes tens of minutes and a few GB of disk. It logs
`index_search_index_building` and `index_search_index_built`, or
`index_search_index_failed`, after which the next pass retries. Ranking gives
the same order without the indexes, only slower. A new embedding model gets its
own HNSW index on the next pass.

### Index matching

Every run matches the shared index after it refreshes the watched boards.
`MATCH_CANDIDATES` (default 2,000) sets how many best-ranked openings that pass
the saved settings a run keeps, and `INDEX_TITLE_TRIAGE=0` sends new candidates
straight to screening. Only candidates without a current assessment cost money.

From the repository root, run the offline backtest against a local restore:

```sh
uv run --locked --python 3.12 --directory server python -m rolewatch.evals.targets.index_match \
  --backtest "$PWD/data/evals/index-backtest.json" --recorded-queries PRIVATE_REPLAY_DIR
```

`--recorded-queries` names a private shared provider-reply directory that
replays exact query embeddings; without it the backtest only checks labels and
reports no ranking recall. The restore must hold the production posting
embeddings for the matching model. The backtest reports missing embedding
evidence and still checks each labeled opening. Pass `--decisions` with a
private owner `decisions.json` to report that panel separately, and `--labels`
with a private JSON array of objects containing `workspace` and `opening_id`.
The report counts strong positives with ranking evidence, recall and dismissed
exclusions at 1,000, 2,000, and 5,000, and every positive dropped by a saved fact.
Keep reports and input files under `data/evals/`.

For a rollback on schema 46, build the pre-cutover release with migration 46
added. Copy `ranking_evidence` from `server/rolewatch/migrations/index_match.py`
and its entry in `store.MIGRATIONS`. The migration adds
`location_keys.confirmed` and `read_demand`, which the old code ignores.

On a later schema, the API and worker refuse to start with that build. Before
deploying a cutover rollback, verify that the rollback build starts both
services and completes a search on a restore of the deployed schema. Keep
`discovery_leads` until the owner releases the rollback requirement. Export the
table before dropping it if the owner needs its history.

### Continuous matching (schema version 47)

Accounts no longer keep a search schedule. After each full boards crawl the
worker queues one search per active account, and saving changed search
preferences queues one at once. Accounts that have not signed in or saved
anything for 14 days wait. Migration 47
removes saved schedules, turns a paused schedule into the paused switch, adds
`jobs.surfaced_at` (set for jobs already in an inbox) and the inbox visit
times, and needs no backfill.

The first refresh after deploy matches every active account at once against
the latest crawl, so expect a burst of screening bounded by each account's
limits and the shared daily limits. Later refreshes only screen openings that
have no current assessment. An account still without a search an hour after a
refresh raises the `refresh_not_matched` watchdog stop.

To roll back, deploy the previous release with migration 47 added (the
`continuous_matching` module and its `(47, ...)` entry in `store.MIGRATIONS`):
the new columns are additive. Saved schedules are not restored, so on the
older release accounts search only when started by hand until they set a
schedule again.

### Inbox without runs (schema version 49)

Users no longer see runs: the inbox shows one matching status line
(`GET /api/matching`), and `/runs`, Run search, the run banners and the pause
switch are gone, with their `/api/runs` endpoints. The admin panel lists index
crawls and every account's matching passes from the last two days
(`GET /api/admin/pipeline`) and can cancel a stuck pass. A run paused for
provider billing resumes at the next index refresh. Migration 49 removes the
saved `matches_paused` key, so an account that had paused is matched again
unless it is dormant.

To roll back, deploy the previous release with migration 49 added (the
`drop_pause` function and its `(49, ...)` entry in `store.MIGRATIONS`). Paused
accounts stay unpaused on the older release.

### Hand discovery jobs over to the index

Before the cutover, per-user discovery kept jobs it found on boards nobody
watches, and on web pages, open by reading them again. Nothing reads those
sightings after the cutover. Once the release that removes per-user discovery
is deployed, report what handing them to the index changes:

```sh
python -m rolewatch.pilot hand-over-postings
```

The report counts inbox jobs that stay open, jobs that leave the inbox because
the index has their opening closed, jobs that leave because the index does not
hold them under one opening, and applications whose Closed label the hand-over adds or removes, with examples. It
changes nothing. It first copies each application's requisitions that discovery
verified into the job's identity keys, since discovery history is no longer read.
With the owner's approval, run it again with `--apply` outside
crawl windows, then again once the next boards crawl and the Workday and
slow-site runs that follow it have finished. Those runs publish between slots,
and each rerun links any application whose opening they published since the
last; linking is idempotent, so a further rerun is safe. Each
application, and each job only those sightings kept open, that the index holds
(by posting key, or as the one opening sharing its identity keys) is linked to
that opening, and the untracked sightings stop counting as open. Applications
are linked even when nothing sights them any more, because matching skips jobs
the user already decided on. Checks that found a page gone are kept. Rolling
the release back does not undo the hand-over, and rerunning `--apply` does not
either. The previous release keeps an inbox job open only while its linked
opening is open. It labels an application Closed only when a kept check found the
page gone and no other source still shows it, and it ignores the index for that
label, so an application the index closed shows no label there. An application
whose cleared sighting was on a web page stays closed even when a later search
finds the job again.

### Employer registry and dedup recheck

Migration 50 adds the employer registry, drops `openings.employer`, keys
`jobs` and blocked companies by employer key, and adds the dedup decision log.
It backfills `jobs.employer_key` and rekeys blocked companies and source
discovery's backoff, which takes seconds and fits the pre-deploy timeout. Run
the deploy outside crawl windows so the `openings` changes don't wait on crawl
writes. After the deploy, the worker builds the dedup indexes
(`openings_role`, `openings_role_places`, `openings_unsigned`) concurrently,
with the search indexes, before the next crawl needs them. Openings start unsigned: the next crawl's dedup step signs every
opening (employer key, role, places) in batches, then compares every opening
never compared before. Measured locally with a pool, signing takes about
0.25 ms and comparing up to about 2 ms per opening, so the first crawl after the
deploy runs roughly an hour or more longer on the current index; later crawls
sign and compare only new and changed openings. A rollback release that knows only
migration 49 refuses to start on the migrated database.

After the deploy, report which past merges today's rules would not make:

```sh
python -m rolewatch.pilot recheck-merges
```

It prints how many merges stay and how many would be reversed, with examples,
and changes nothing. With the owner's approval, run it again with `--apply`
outside crawl windows. Each reversal is saved as a `different` dedup decision.
Rolling the release back does not merge the openings again.

### Versioned index board facts

Run migration 35 outside crawl windows with index writers stopped. Complete it
before starting the new services so the default 120-second Railway pre-deploy
timeout does not interrupt the migration. It rekeys
posting history and pending location batch items. It keeps description facts by
their existing text digest and moves saved vectors to keys for the text embedded.
It deletes duplicate history rows only when the new version key matches a kept
row and no opening, posting presence, or pending batch references the duplicate.
The migration logs the deleted row count and posting bytes. PostgreSQL can reuse
that space after vacuuming.
Board facts on existing versions stay unread until the crawler reads each posting
in full. Reused details and failed reads keep the last verified state. The location
backlog runs under the existing daily index facts budget.

The index version uses the publisher fields in `index_version.POSTING_VERSION_FIELDS`
and the raw fields each board-facts mapping in `boards/facts.py` declares. The reader
revision hashes the raw contents of each file in [`_FACT_READER_FILES`](../server/rolewatch/index_version.py)
in list order. A rename preserves the digest if the entry keeps its position and
the file keeps its bytes. The API and worker activate the revision at startup.
A changed digest also invalidates the location keys used for matching. Until
each posting's keys are rebuilt, it passes the location prefilter and loses any
confirmed-location ranking boost. Each location-key scan rebuilds keys for up
to 50,000 openings.
The worker refreshes older verified facts in background batches from saved
posting payloads, starting with the current versions of open postings. Stale
facts stay unread until the batch refreshes them. The eligibility check can
keep a posting during that window if the only evidence of a conflicting
restriction is in its stale board facts. The refresh uses no source requests
or paid reads.
Check the share of open postings with current board facts and the number of new
posting versions during the first few crawls after deploy.

Keep these inputs out of formatting and comment-only sweeps. Treat a move or split
as a data migration. Keep every file that supplies reader behavior, including the
location data, covered by the digest. Compare the reader and location-key revisions
on both trees and replay the same fixtures to check saved board facts and posting
version keys. For equivalent behavior, preserve the active revisions or provide a
migration for existing facts and keys. When saved facts need to change, replay
affected postings through `index_version.read_board_facts` and check that the
resulting facts lead to the expected eligibility decisions. Run the
`posting_facts_board` and `eligibility_check` benchmarks and plan for the refresh.

Verify the migration on a restored backup before deploying. A release that expects
an older schema refuses to start on this database. Roll back with a forward fix
that retains migration 35.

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
disposable PostgreSQL 16 container with pgvector installed. It checks a read and write under the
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

## Production read-only SQL

Agents and operators read production through the `db-readonly` Railway
service, a [pgweb](https://github.com/sosedoff/pgweb) gateway on HTTPS with
basic auth. It connects to the API's database as `agent_ro`, a login with
`pg_read_all_data`, `pg_monitor` and `BYPASSRLS`, so it sees every workspace
but cannot write. The role also defaults to read-only transactions, a 60-second
statement timeout and five connections, and pgweb runs with `--readonly` and
`--lock-session`.

```sh
ops/prod-sql.sh "SELECT count(*) FROM jobs"
ops/prod-sql.sh --csv < query.sql
```

The script reads `ROLEWATCH_PROD_SQL_URL` and `ROLEWATCH_PROD_SQL_PASSWORD`
from the environment or the repository's `.env`. The password is the
`PGWEB_AUTH_PASS` variable on the `db-readonly` service. Cloud sessions get
both from the environment settings, whose network allowlist includes the
gateway host. Send one statement per call. Keep queries bounded with `LIMIT`
and filters, since results return in one response.

Roles are not in database dumps, so after a restore onto a new cluster
recreate the login as the database owner:

```sql
CREATE ROLE agent_ro LOGIN BYPASSRLS CONNECTION LIMIT 5 PASSWORD '...';
GRANT pg_read_all_data, pg_monitor TO agent_ro;
ALTER ROLE agent_ro SET default_transaction_read_only = on;
ALTER ROLE agent_ro SET statement_timeout = '60s';
ALTER ROLE agent_ro SET idle_in_transaction_session_timeout = '60s';
```

To rotate the gateway password, change `PGWEB_AUTH_PASS` and update each copy.
To rotate the database password, run `ALTER ROLE agent_ro PASSWORD '...'` as the
database owner and update `PGWEB_DATABASE_URL`. If the API moves to another
database, point `PGWEB_DATABASE_URL` at it too. To remove access, delete the
service and run `DROP ROLE agent_ro`.

## Job index crawls

The worker crawls every active index source at 05:00 and 17:00 UTC, in three runs per slot (`crawl_runs.scope`,
migrations 33 and 40): boards, slow sites and Workday. The slow sites are the kinds that read every posting's page,
often minutes to half an hour per site (`index_store.SLOW_KINDS`: iCIMS, Oracle, Taleo, JSON-LD sites, Teamtailor,
Breezy). The boards run reads every other source, ends in a few hours, then deduplicates, embeds and stores the
coverage scorecard. It reads in lanes: each platform host (a host with at least 20 active
sources, such as Greenhouse's API, read eight requests at a time), employer sites with extractors, and one shared
lane for employers' own sites. A host that answers 429 or 503 backs off and halves its requests in flight until it
recovers. Four writers save the reads as they finish, and a posting unchanged since its last read only refreshes its
sighting. A detail board fetches details for new requisitions, and rereads a known posting's details once they are
five days old (`posting_presence.detail_read_at`), however often its site is read. A detail page that fails, such as
an ad with an empty body, leaves the read complete, since the listing still names it: a known posting keeps its last
read and a new page waits in `pages_without_posting` (retried next crawl when the failure may pass). Only a read whose
detail pages all fail, at least five, fails as a whole, and its pages are retried next crawl. On Workday any failed
page fails the read, since its saved requisition can differ from the page's key. Change feeds read after the boards.
A source paused after five failed reads (other than an extractor site, which its own generation retries) is read again
a week after its last failure and resumes when that whole read completes; a change feed's windows move its cursor on
the way. A pause for review, such as held closures, clears the failure count, so
that source stays paused. To suspend an adapter, pause its sources by kind and clear
their consecutive failure counts so the weekly retry leaves them paused. To roll back
a registry harvest, retire the affected sources with origin `harvest`.
To stop new deduplication merges, deploy a worker that skips
`index_dedup.dedup_new_openings`. Reverse affected merges with `index_store.unmerge_opening`.

The slow sites and Workday runs roll: each reads its sites the least recently read in full first, and when the next
slot comes it starts no new sites, reads in flight save what they fetched as partial reads, and the run ends
(`summary->'left_unread'` counts the sites it did not reach). The next run starts with those.

A deploy stops the worker with SIGTERM, then SIGKILL once the service's draining time passes. On SIGTERM the worker
starts no new work, and every crawl stops its reads the same way: reads in flight save what they fetched, without a
step, and the run stays running. Within 90 seconds the worker logs `worker_drained` (`outcome` saved or timed_out)
and exits; background work that can't stop at once, such as a harvest's download, ends when Railway kills it. The next worker takes the run over once its lease expires and reads those sites again, reusing the details
they saved. The worker service needs `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=120`; without it the old container is
killed at once and long site reads start over on every deploy.

The Workday run reads only the sites the daily Workday file left out (see below), since our IPs get about 9,000
requests a day through and reading every site would take over 100,000. It reads in one lane per egress proxy IP, one
site at a time: the IP's pace sets its requests either way, and a listing read slowly changes midway. A listing that
changes during all three passes still gets the pages it named read, as a partial read that closes nothing and leaves
the site without a complete read.
Workday throttles a whole IP, so each IP paces itself: a 429 makes it rest (60 seconds, doubling while 429s continue,
up to 30 minutes, or the capped Retry-After) and halves its request rate, and each success raises the rate a little.
A resting IP sends nothing, and the run waits it out rather than failing the read. A 503 fails only its own request.
On slow IPs a site can wait more than one slot. Workspace runs share the IPs: they wait out a rest of up to 15 seconds, and a
board that meets a longer one gets a second pass, which waits out rests for up to 60 seconds in all. The worker logs `workday_pace` per IP every five minutes
with its successes, 429s, request interval and rest; this shows the rate each IP settled at:

```sh
ops/prod-sql.sh --csv "SELECT id, slot, state, summary->'sources' AS read, summary->'left_unread' AS left_unread
  FROM rolewatch_index.crawl_runs WHERE scope<>'boards' ORDER BY slot DESC LIMIT 6"
```

Each `crawl_steps` row records the read time (`duration_ms`, including waits
for request slots) and the save time (`write_ms`), so this shows where a run's
time went:

```sh
ops/prod-sql.sh --csv "SELECT s.kind, count(*), sum(c.duration_ms)/1000 AS read_s, sum(c.write_ms)/1000 AS write_s
  FROM rolewatch_index.crawl_steps c JOIN rolewatch_index.sources s ON s.id=c.source_id
  WHERE c.run_id=(SELECT max(id) FROM rolewatch_index.crawl_runs WHERE scope='boards' AND source_ids IS NULL)
  GROUP BY 1 ORDER BY 3 DESC"
```

The weekly index coverage audit uses SerpApi or Adzuna. Enable each on the worker
with its credentials (`SERPAPI_API_KEY` or `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`)
and its daily call limit (`ROLEWATCH_SERPAPI_DAILY_CALL_LIMIT` or
`ROLEWATCH_ADZUNA_DAILY_CALL_LIMIT`). A full audit needs 152 calls available
per provider after accounting for calls already used that UTC day. The worker
can save a partial scorecard if a provider reaches its limit. Removing a provider’s credentials skips
that provider. With neither configured, the worker skips the audit.

### Closure audit

Weekly, the worker reads a random sample of postings again through the crawl's own readers and saves a scorecard
(`coverage_scorecards`, sample `closures`). It reads a listing board whole, and only the sampled pages of a board that
reads each posting's page (a JSON-LD site's sampled pages are read one by one; a page whose link no longer routes to
its board stays `unknown`). The inbox sample leaves out jobs hidden by an employer exclusion or an excluded location.
It counts a posting live when the board lists its key or its URL's identity, since a Workday file posting can carry a
key its page does not. It samples up to 300 postings users see in an inbox, up to 50 open postings per source kind
and read bucket (`fresh`: the board's last full read is under 36 hours old, `stale`, `never`, or `file`: only the
Workday daily file holds it), and up to 50 per kind of the postings closed in the last three days. Each cell counts
postings the board lists now (`live`), postings a complete read no longer lists (`gone`) and postings on boards it
could not read in full (`unknown`); `moved` counts live postings whose page now shows another URL, as SmartRecruiters
does for a reposted ad's old ID. `wrong_share` is the gone share of the open samples, and the share of the closed
sample live at its own URL (a moved one closed rightly: the repost is an opening of its own). `misses` lists up to 100 wrong ones per sample; `present_by_read` counts present postings per kind and bucket (only
`fresh` boards close by their reads), and `closure_lag` gives the hours between the last sighting and the closure.
The audit changes no posting. It runs again on a new worker when a deploy stops it. Stops: `closure_audit_failed`
(urgent) when an audit fails, retried the next hour; `closure_audit_overdue` when the last scorecard is over eight days
old.

```sh
ops/prod-sql.sh "SELECT created_at, scorecard->'cells' AS cells FROM rolewatch_index.coverage_scorecards
  WHERE sample='closures' ORDER BY created_at DESC LIMIT 1"
```

To check a phase's effect without waiting a week, run `python -m rolewatch.closure_audit` from a shell with the
worker's environment. It prints a scorecard and saves nothing.

### Workday daily file

With `ROLEWATCH_WORKDAY_FEED=on` on the worker, it imports Stapply's CC0 Workday file (about 1.1M postings, published
daily at about 14:30 UTC) once per new file. Each worker checks the manifest at most hourly, pins the file by its hash in
`rolewatch_index.feed_files`, and downloads and imports it in a process of its own (inside the worker it would share one CPU core with
the crawl and screening). The claim is a lease the worker renews each minute; a worker killed outright, or unable to
reach the database to release it, lets it lapse after 10 minutes. A worker renews, releases and finishes the file only while
its lease is still the current one, and stops its import when another worker has taken the lease over. A deploy stops that process and releases the claim. The next worker resumes after the last
saved row group (`feed_files.saved_groups`), checking again every minute while another worker still holds the file. The import saves each row under its Workday site, registering sites the index lacks with origin
`workday_feed`. A posting is identified by its requisition, as our own detail read keys it. A newer row also
replaces the text of a posting our own reads saved, since scheduled Workday reads leave the sites the file covers. A
sighting older than our own last read changes nothing, and a file never reopens a closed posting.

A file never closes a posting. A present posting its site's rows leave out becomes a closure candidate
(`posting_presence.feed_missing_since`), unless our reads saw it after the file's snapshot. A site whose rows would
leave out more than half its present postings counts as not read that day. Candidates are checked on demand: those
that pass a workspace's cut or sit in an inbox become due (`check_due_at`), and the Workday run checks them before
any site (up to 2,000 a run), then up to 2,000 others after every site is read. Until checked, a candidate stays visible, and its job
card shows "may be closed". The Workday run leaves out the sites the file read within three days (an import can land a day after its snapshot).

Stops: `workday_feed_failed` (urgent) when an import fails, which releases the file so the next hourly check resumes
it; `workday_feed_stale` when no file finished in 48 hours; `workday_checks_overdue` when a due check waits over two
days; `workday_sites_unread` (checked whether the file is on or off) when a site outside the file goes 36 hours, three slots, without a complete read, whatever stalled it: a blocked IP, the paused Workday scope or failing reads. To roll back, set `ROLEWATCH_WORKDAY_FEED=off`: the importer stops, and candidates stay
open until our reads check them.

To count what a file would add, or import one by hand:

```sh
uv run --directory server python -m rolewatch.workday_feed path/to/workday.parquet --dry-run
```

To judge a file before it feeds the index, pin dated files and the Workday user finds into a panel, then run the
`workday_feed` eval. It reports which finds a file held within their found-time window, the share with a
description, boards covered, churn between files and the checked drop sample. `index_coverage` reports Workday
recall split by read path (the file, our reads, both, either).

```sh
uv run --directory server python -m rolewatch.evals.targets.workday_feed --pin data/evals/workday-feed/dec9 \
  2026-12-09=path/to/workday.parquet --checked checked-drops.json
uv run --directory server python -m rolewatch.evals workday_feed --dataset data/evals/workday-feed/dec9
```

To try a crawl change quickly, crawl a chosen subset now. It runs as its own
run beside any scheduled crawl, saves into the index like one, skips the
deduplication and coverage steps a full crawl ends with, and prints read and
save time by kind:

```sh
uv run --directory server python -m rolewatch.index_crawl --kind greenhouse --limit 200
uv run --directory server python -m rolewatch.index_crawl --host api.ashbyhq.com --source 42 --source 43
```

Filters combine, and `--limit` picks matching sources at random. Locally it
crawls the database in `DATABASE_URL`. For production, run
`python -m rolewatch.index_crawl ...` in the worker container through
`railway ssh --service worker`, from a machine with Railway SSH keys. A subset
run whose process stops is finished by a worker, like an interrupted scheduled
crawl.

## Database maintenance

Watch the production `db-volume` chart in Railway and investigate when usage
reaches 75% of capacity. Each week, run the report from the repository root in
an environment with `psql` installed and network access to the database used by
the API. Set `DATABASE_URL` to an operator connection URL with permission to
list WAL files.

```sh
psql -X -qAt -d "$DATABASE_URL" -f ops/database-health.sql
```

Schedule production volume resizes outside crawl windows. Railway restarted PostgreSQL
when the Workday import prompted the increase from 20 to 40 GB on December 9, 2026.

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
