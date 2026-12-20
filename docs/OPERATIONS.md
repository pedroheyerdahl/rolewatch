# Rolewatch operations

Run hosted application commands inside the Railway environment.

## Hosted setup

| Services | Settings |
| --- | --- |
| Web, API, worker | `ROLEWATCH_AUTH_MODE=workos` |
| API, worker, backup | `DATABASE_URL` pointing to the same dedicated PostgreSQL database. The API and worker log in as `rolewatch_app`, which owns the schema but is neither superuser nor `BYPASSRLS` ([Application login](#application-login)); the backup logs in as the superuser. |
| API, worker | `OPENAI_API_KEY` required for the worker and model-backed API features |
| API, worker | `AI_GATEWAY_API_KEY`, optional. When OpenAI refuses a call for billing, chat, Responses, embedding calls and new Batch submissions run through the Vercel AI Gateway for 10 minutes, then direct is tried again (an `ai_route_gateway_fallback` stop goes in the daily digest, not an urgent billing alert). A batch is collected at the provider that accepted it, so one in flight at OpenAI stays there. Gateway Batch reads cost the same and reserve their input at a byte bound, since the gateway cannot count tokens. `ROLEWATCH_AI_FALLBACK=off` keeps every call direct. Never set `OPENAI_BASE_URL`: it moves every call to the gateway for good. When the last route also refuses for billing, OpenAI-model calls pause for 10 minutes: a screening run pauses as for any billing refusal, other checks wait in the queue and index passes stop, instead of sending every item to a refusal. |
| Worker | `EXA_API_KEY` for careers discovery and screening research |
| Worker | `ROLEWATCH_EGRESS_PROXY_URL`, one or more `http://user:password@host:port` proxies with fixed IPs, separated by spaces or newlines. Webshare's `ip:port:username:password` list lines also work. Reads of Workday, iCIMS, Oracle Recruiting, Taleo, SuccessFactors, and Rippling go through them, because those hosts throttle or refuse Railway's shared egress. Each host always uses the same proxy. Each proxy IP paces its own Workday requests (see [Job index crawls](#job-index-crawls)). |
| API, worker | `ROLEWATCH_BOT_SIGNING_KEY`, the crawler's Ed25519 signing key as its base64 32-byte seed (`python -c "import base64,os;print(base64.b64encode(os.urandom(32)).decode())"`), the same on both. Source requests from either are signed with it ([Web Bot Auth](https://developers.cloudflare.com/bots/reference/bot-verification/web-bot-auth/)), and the web app serves the public key, signed by the API, at `/.well-known/http-message-signatures-directory`. That URL is what Cloudflare's verified bot form takes. Unset, nothing is signed and the directory answers 404. |
| Worker | `SOURCE_DISCOVERY_DAILY_USD`, the dollars [source discovery](AI_WORKFLOWS.md#512-source-discovery) may spend per UTC day on employer lookups and planning and running demand-driven web searches. Unset or `0` stops new discovery from the next check, including the lookup of companies to cover that no source names, so their careers pages are not found until it is set again. To roll back sources it already added, also pause the index sources with origin `discovery`, since crawls read every active source. Its spend also counts against the background share of the [daily inference ceiling](#daily-inference-ceiling). |
| Worker | `EXTRACTOR_WRITER_DAILY_USD` enables new or replacement extractors. Unset or `0` disables paid generation. [Long-tail index sources](#long-tail-index-sources) |
| Worker | `ROLEWATCH_WORKDAY_FEED=on` imports the [Workday daily file](#workday-daily-file). Unset or `off` leaves it off. |
| Worker | `ROLEWATCH_CRAWL_SCOPES` selects scheduled scopes. Unset runs all three. Use `slow,workday` to skip scheduled boards or `boards,slow` to skip scheduled Workday. To stop on-demand reads too, use the adapter suspension procedure. The worker logs `gc_pause` when a garbage collection stops it for a second or more. Every 10 minutes it logs `worker_memory`: resident memory (`rss_mb`) beside what the C allocator has in use (`malloc_used_mb`), holds free (`malloc_free_mb`) and has mapped (`malloc_mapped_mb`), with Python's live block count and the thread count. A large free figure means the allocator is keeping freed memory, and a large used one means live objects. |
| Web | `TURNSTILE_SITE_KEY` and `TURNSTILE_SECRET_KEY` from a Cloudflare Turnstile widget for the site's domain turn on the [signed-out preview](#signed-out-preview) where signup is open. Without them, Railway hides the preview and the landing button goes to signup. |
| API | `GUEST_PREVIEW_DAILY_USD`, the dollars every signed-out preview together may spend per UTC day (default 5), inside the [daily inference ceiling](#daily-inference-ceiling). `0` turns previews into the "full for today" page. |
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
For open signup, use `signup-cta-clicked` and `signup-completed`. With the
signed-out preview on, the landing button reports `preview-cta-clicked` instead. The completion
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

Models and discovery budgets live in [Rolewatch config](../server/rolewatch/config.py). Every active account is matched after each full boards crawl. Saving changed search preferences also queues a match. Accounts that have neither signed in nor saved anything for 14 days wait.

#### Daily inference ceiling

Set `INFERENCE_DAILY_USD` on the API and worker (default $20 per UTC day).
The ceiling covers paid workspace and index calls. Live evaluations outside a
workspace can incur provider charges under their own evaluation limits.
Admin's AI spend combines estimated charges, unreported attempts at their
reserved cost, and in-flight holds from `rolewatch_control.provider_usage`. Calls are priced at the rates of the
model requested, whatever name the route reports. An attempt that ends without usage, such as a timeout, counts at
its reservation and logs `provider_usage_unpriced`, which is emailed; a refused request counts nothing.
Admin shows background spend against its reservation ceiling, 75% of the
base limit plus any backlog allowance. Batch settlements can push spend above
that ceiling. Shared reads and guest previews count as foreground.
`rolewatch_control.daily_budgets` breaks down named charges by activity.
Discovery, extractor generation and guest previews also have their own caps.

Set `INFERENCE_BACKLOG_USD` and `INFERENCE_BACKLOG_UNTIL` on both services to
add the same amount to both ceilings through the specified UTC date. Remove
them after `inference_backlog_ended`. A zero base with no allowance stops new
paid workspace and index calls. Ceiling stops (`shared_inference` or `shared_background`) alert
immediately and retry after midnight UTC. Provider credit refusals are separate.
`spend_spike <step>` flags a step when yesterday's spend plus open holds is at
least $1 and over twice its median settled spend for the prior seven UTC days.

Index location reads need a worker key with Files and Batches read/write access.
The worker checks for unread postings every hour, independent of crawls, and
submits location batches for search-selected postings first. The index charges
these to `index_facts`, capped at $1 per UTC day inside the existing background
share. Leave the optional backlog allowance unset for this rollout. Detail
reads count separately as `index_details` within the same background share.
A location Batch request can carry two postings from the same priority group
and reasoning effort. It keeps a full 8,192-token output hold per posting and
reserves input from the entire request's byte bound. A single posting uses
its counted input when the provider can count it. All holds use the highest
input rate at the Batch price. When rolling back to a worker that cannot
decode paired replies, drain paired batches first, including reservations
without a provider batch ID. The $1 slice fits at
most 488 simultaneous reads before input costs. The worker polls every minute, settles
to reported usage and reuses released capacity after a successful completion,
with up to 12 batches in flight. A failed or expired batch waits for the next
hourly check. Exhausting the slice logs `index_facts_idle` with `reason=budget_spent` and `scope=index_facts`. Idle outcomes log a reason (`budget_spent`, `nothing_fit`, `cancelled`), and each submission logs `index_location_batch_submitted`. Batch logs give
both posting reads and provider requests. Selection reads the read key stored on each posting version, not the posting text, so it takes seconds and a worker restart costs little. A submit saves the provider's input count for each read as it goes, so a submit cut short by a deploy reuses those counts on the next try.

#### Index location backlog

Run from the server environment against the target database to count location
reads due, estimate their cost, and check how many earlier reads can be reused.
With a zero ceiling, the command reports prospective reuse without saving facts,
refreshing keys or calling the provider. Worker polls process up to 500 demanded
versions for free, even when new paid reads are disabled or every batch slot is
full. Demanded versions still waiting for a read can be checked again after an
hour. Location reads share a key across postings with the same title, board
labels, clipped description and placement status. A placed option has a clear
hiring area or worksite countries. Uncertain offers, unread modes and inferred
sites still require the reader. Detail reads use just the
title and description.
The coverage report separates Workday listings that need the employer page
(`on_demand`) and computes `unread_share` over the remaining openings.

```sh
INFERENCE_DAILY_USD=0 INFERENCE_BACKLOG_USD= INFERENCE_BACKLOG_UNTIL= python -m rolewatch.index_crawl facts-backlog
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

To cap total workspaces in either mode, set
`ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES` to the same positive value on the API and
worker. The cap includes existing workspaces. Paid calls share the
[daily inference ceiling](#daily-inference-ceiling).

Each user workspace has a **$2.00 monthly provider budget** per UTC month.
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
and metered under `shared_reads`, not billed to the account that happened to
screen the posting first. They are foreground work, so they share the whole
[daily inference ceiling](#daily-inference-ceiling) with screening, not the
background share.

### Signed-out preview

Where signup is open, the landing button opens `/preview`. A visitor gives up to
five job titles, optional skills or focus areas, a country, work setups and an
optional minimum pay. Résumé import leaves one title slot open for editing. See the
[preview screening and ranking rules](AI_WORKFLOWS.md#55-posting-screening). Candidate
outcomes and the search's stop reason appear in the API logs. The first five
candidates can fetch missing shared facts. Later candidates use saved facts.
Guest matching does not enqueue the index's background fact reads. Guests never see
posting links.

Guest work is billed to the index workspace under `GUEST_PREVIEW_DAILY_USD`.
Description reads count as shared reads, because every account reuses them.
Both are foreground work under the daily inference ceiling. A spent guest budget logs `paid_limit_reached` with reason
`budget_guest_preview` (in the daily stop summary) and visitors see "Previews are
full for today". Employer research is skipped to keep the wait short. The web
checks Turnstile once per half hour per visitor and limits each IP to 10 preview
requests an hour.

The answers stay in `rolewatch_control.guest_previews` for a day, keyed by a signed
cookie. Signing in with a new account, or one with no profile or preferences yet,
carries them into the account. Its first search starts at once when the visitor
described the work they want; otherwise the account confirms it first.

The browser keeps the answers and completed cards in the current tab for up to a day.
Signup imports only an explicitly selected search. The tab assigns the search
revision before sending the request, so signup can still take the exact answers if
the response is lost. A search can attach an uploaded résumé only if the tab
supplies that upload's revision. Stale selections return the visitor to review
their saved answers, including after signup when the change happened during verification.
The daily budget message is not restored after reload, so visitors can retry from the pay step.
During matching, the stream reports how many openings have been checked. The
`guest_preview_response` event records the streamed result's status and elapsed time.
The browser gets its preview cookie before starting a match. Starting a résumé
upload or match refreshes the preview's one-day retention period. The API takes
the match lease before streaming. If the API rejects an expired preview, the
web replaces its cookie so the visitor can retry with a fresh ID.
A duplicate attempt or a reservation blocked on the same row returns 409. At 95 seconds the API returns the cards already
screened, or a retryable timeout if none are ready. The lease clears when
in-flight work finishes and expires after ten minutes if the API stops first.
The web reads the title and focus-area limits and the country list from
`GET /internal/guest-preview`.

### Provider limits and usage

Call limits count UTC-day attempts. The coverage audit uses the SerpApi and Adzuna limits. Jev is evaluation-only. OpenAI and Exa use the [dollar ceilings](#daily-inference-ceiling).

Guest previews and requested searches that start before a workspace's first useful
search finishes use the standard tier through completion. Later searches, scheduled
refreshes, re-screens, checks without a run, and background index work use Flex.
Queue priority and provider tier are separate: promoting a check keeps its owning
run's tier. On the AI Gateway, only Flex requests pin their provider to OpenAI.
Standard requests keep the gateway's normal provider routing. Flex requests refused
for capacity or unsupported by the model fall back to standard and log
`flex_unavailable` with the step. Each call is priced at the tier its reply names.
Evaluations use Standard and saved-answer replays use cached replies. Every model call logs
`openai_input_usage` (or `index_location_batch_finished` for Batch) and every Exa search logs `exa_usage`, each with
its step and cost.

Admin shows workspace activity and matching pass outcomes. Last active updates
on sign-in or a successful write. Workspace totals start when metering began.
Evaluation reports track their own spend.

### How screening spends calls

Screening reads facts in order: the job board's own fields, then the application
form, the description, and employer research, and checks the saved settings in
code after each stage. A clear conflict ends screening at that stage; a conflict on
a fact the description also reads (location, pay, employment type, payroll,
headquarters) first waits for the description, which can offer another option or
the candidate's own pay range. Facts read
for a posting version are saved for every workspace and the job index, so each
description read can serve another screening. Employer research searches the company, never the posting, for
its headquarters and its hiring areas, and workers share each successful search for 15 days. Fit runs last.

Each workspace saves the replies of the steps that read its profile (the fit step
and its conflict confirmations) by step digest and exact input. The fit step's
input names the employer by its registry key, so a better display name keeps the
reply. A re-screen after a policy, board-fact or location change, or a profile edit
those steps do not read, reuses the saved reply and runs only the code checks. A
reply no re-screen used for 30 days is deleted.

A daily limit holds the assessment until the next UTC day, and the monthly limit
until the 1st of the next month. A
stage that cannot be read after the worker's last attempt publishes the opening
with that stage's facts marked unread, and the card lists them under Things to
confirm. If every provider route refuses for billing, restore credit. Checks
that need the provider retry after its cooldown. Checks that can finish from
saved answers keep running.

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
Append migrations to `MIGRATIONS` and keep applied migrations intact. Rehearse
upgrades on a populated restore and verify workspace isolation, posting links,
saved decisions, and grants. Historical migrations still run when the database
ledger is behind them, including on a fresh install. Keep the behavior of any
helpers those migrations call compatible with the schema at that step.
[Migration order](../server/rolewatch/store.py)

Read the source version from `rolewatch_control.schema_migrations` and the target
from the release's migration registry. Check the
[release-specific procedures](#release-specific-migration-procedures) for the
versions the upgrade crosses. For a migration that needs a maintenance
window, stop database writers and run the target build's migration in the target
environment before starting the API or worker. After a migration commits, use a
fix that supports the database's actual schema. If an incident requires restoring
a pre-upgrade backup, preserve writes made since that backup and confirm the
release supports the restored schema before reopening traffic.
[Backups and recovery](#backups-and-recovery)

The database accepts 97 app connections (`max_connections` 100, 3 reserved). A deploy replaces the old worker, which drains
for up to 90 seconds, while the new one starts, so a worker holds the worker slot (an advisory lock on a session of its
own) for its whole life and a new one waits for it before opening its pool. At most one worker pool (67 connections, plus 1 for the lease heartbeat)
exists. Each overlapping API can use eight workspace and five guest connections.
Two API instances, the worker pool and heartbeat, and both workers' slot sessions
use up to 96 connections before other unpooled sessions, such as skill analysis.
A process that finds no free connection while starting (the pre-deploy migration, the API's schema check)
retries for 60 seconds before it fails, so a burst of deploys queues instead of failing the release. A worker's wait
for the slot logs nothing and ends when its deploy is replaced. Each Railway service has watch paths set on the
service itself (not in this repository): `api` and `worker` use `/server/**` and `web` uses `/web/**`, so a commit
that touches only workflows, docs or other folders deploys nothing, while a dependency update under `/server` or
`/web` (such as `server/uv.lock`) still deploys the services that read it. To check or restore them, set and read back
`watchPatterns` on each service instance through the Railway API. Each of the three also has "Wait for CI" on
(`checkSuites` on its deployment trigger): Railway deploys a commit on `main` only after every GitHub workflow that runs
on that push (CI and Dependency audit) has passed, and skips the deploy if one fails. A later green commit deploys as usual.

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
replica from the outgoing release. Stop any standalone backlog commands.

Migration 68 adds the Workday requisition queue and a nullable location digest to the board facts table. The existing
board refresh fills it, starting with open postings. Screening can read the frozen
payload immediately. Background selection waits for the matching board revision.

The new worker collects outstanding description-only batches at the original provider,
including reservations interrupted before submission. It stores those answers
under the original description keys and settles the original holds. Those answers
lack board labels and cannot satisfy the new reader. If a worker encounters an
unknown reply format, the reservation stays pending. Use a compatible build on
the current schema to resume collection. A schema 67 worker cannot start on 68.

Deploy the API and worker from the same commit. Check API health and
the worker heartbeat, then reopen traffic and restore autodeploys.

The worker upgrades actionable queued assessments before any model call. It
keeps the saved posting, profile and last result while screening is pending.
A previous result with unknown location waits outside the inbox while the new
check is queued or running. A manual restore or cancellation keeps it visible. A policy-only change reuses saved facts. The combined location reader requires a new read for unresolved postings because earlier description-only answers lack the board evidence. Requests
deferred for budget or billing wait until their retry times. The same sequence
applies to rollback. Build the rollback release with the queue guard and the
previous screening policy together. Keep workers stopped if the only rollback
image available predates the guard.

After a policy change is live, each worker queues one rescreen in every account
that shows a result decided under an earlier policy. The rescreen decides each
open job again from the reads and replies already saved, with every paid call
refused, and publishes the new result at once. Only jobs whose new rules need a
read or reply nobody saved wait in the queue, behind first screenings, and pay
for it there. Saved application decisions stay. Search the worker logs for `replay_released` to see checks a
replay sent back for a reason other than a paid call.

### Recover provider reservations after a forced stop

Stop all API replicas, workers, and provider-calling commands. Inspect holds and
pending batches, including those without a provider ID.

```sql
SELECT workspace_id, day, provider, reserved_dollars
FROM rolewatch_control.provider_usage WHERE reserved_dollars > 0;
SELECT workspace_id, day, budget, reserved_dollars
FROM rolewatch_control.daily_budgets WHERE reserved_dollars > 0;
SELECT hold_day, hold_dollars, input_file_id, batch_id
FROM rolewatch_index.description_batches;
```

Leave pending batches for automatic recovery by the worker. Their holds use workspace
`00000000-0000-0000-0000-000000000002` (the shared index), `hold_day`, provider
`openai`, and budget `index_facts`. Leave a balance intact if you cannot
separate its abandoned holds from pending ones.

With writers still stopped, move only confirmed abandoned holds to unreported
provider cost and any matching budget spend in one transaction. Both ledgers
track the same charge. Keep call counts.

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

### Shared posting facts

The writer stores compact facts and both formats can coexist. An empty JSON
object records a completed read. Keep that row and its original reading.

If historical compaction is warranted, rehearse it on a populated restore.
Start with location reads, where most of the saving is expected. Select a small
page by the `(step_digest, read_digest)` primary key within one reader revision
at a time. Stage each valid payload together with its key, original JSON,
`saved_at`, and `saved_xid`. Use the deployed writer's Pydantic options
(`mode="json", exclude_defaults=True, exclude_computed_fields=True`), verify
that both payloads reconstruct identical facts, and omit identical JSON.
Report any rows that fail validation separately.

For each staged page, use a short transaction with lock and statement timeouts.
Disable only `saved_facts_saved_xid` on `rolewatch_index.saved_facts`, update
only `facts` for rows whose original JSON and stamps still match, then re-enable
the trigger before committing. Its normal update stamp would make matching
treat compacted rows as new reads. The table lock from disabling the trigger
blocks concurrent writes until commit, so keep staging and validation outside
that lock. Verify the updated rows' timestamps, transaction stamps and reading
payloads before committing. Roll back on a mismatch or timeout. Pause between
batches, checkpoint after commit, and revisit rows skipped due to concurrent
changes on the next pass.

On the restore, compare matching and unread counts, confirm quote spans and keys
still work, and measure transaction duration, WAL, table and TOAST size, and
backup or replica lag before choosing a pace. Account for old and new tuples
coexisting during updates. Regular vacuum makes dead space reusable. A large
drop in fact bytes may yield little immediate reduction in volume usage.
Retain prior revisions while rollback, in-flight reads or re-grounding can
still use them.

### Job index embedding

The hosted Postgres image must provide pgvector, and the database administrator
must run `CREATE EXTENSION IF NOT EXISTS vector` in the application database
before the first embedding migration. Deploy between the 02:00 and 14:00 São
Paulo crawl slots once the current crawl has cleared.

The worker saves embeddings as `halfvec` for open postings still missing an
embedding for their current version. It checks every hour, independent of
crawls, and runs again at once while a pass embedded some. Embedding spend counts against the background share of the
[daily inference ceiling](#daily-inference-ceiling); with a zero ceiling the worker
skips embedding. Each successful batch is committed.
When the share is reached or OpenAI returns an error, such as a rate limit, the pass
ends, and the next check retries any open postings still missing embeddings.

Check the worker log for `index_embedding_failed` and `index_embedding_deferred`.

The worker also merges repeated openings on its own schedule, apart from the
crawls: hourly, and again at once while a pass compared some. A pass stops after
10 minutes or 400 model calls and leaves the rest for the next pass, the longest
waiting first. Its model calls count against the background share of the
[daily inference ceiling](#daily-inference-ceiling); when the share is spent,
comparisons stop at the first pair that needs one, so the backlog waits. Check the worker log for
`index_dedup_pass`, `index_dedup_deferred`, and `index_dedup_failed`.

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

### Cut over watched boards to the shared index

Drain the old worker before applying migration 60. The migration links
existing canonical jobs only when the active public board and native key
identify one uncontested index opening. It retires the old sighting for a
verified open posting or a closure newer than the workspace's last sighting
and confirmed by a complete shared read. Unresolved sightings retain their
last known state. Existing job IDs, saved application URLs and history carry
over. Rehearse from schema 59 and keep a backup before the upgrade.
To return to the previous release, restore the pre-upgrade database before
starting either service. The restore recovers the migration ledger and the old
worker's board title cache.

Before deploying, check active applications separately from present sightings.
Compare unlinked applications with watched boards using their saved URLs and
known requisitions, including applications already marked off-board. A later
shared read relinks a verified repost to the existing application. Keep
closure evidence for applications the shared index has yet to see.
The shared index accepts a saved Workday route only on the validated public
board, without query or fragment fields. A provider detail response that
still offers the posting is public posting evidence even if its listing omits it.

### Employer registry and dedup recheck

Migration 53 adds the employer registry, drops `openings.employer`, keys
`jobs` and blocked companies by employer key, and adds the dedup decision log.
It backfills `jobs.employer_key` and rekeys blocked companies and source
discovery's backoff, which takes seconds and fits the pre-deploy timeout. Run
the deploy outside crawl windows so the `openings` changes don't wait on crawl
writes. After the deploy, the worker builds the dedup indexes
(`openings_role`, `openings_role_first_places`, `openings_unsigned`, `opening_merges_into`) concurrently,
with the search indexes. Openings start unsigned: the worker's dedup passes sign
every opening (employer key, role, places) in batches, then compare every
opening never compared before. Measured locally with a pool, signing takes
about 0.25 ms and comparing up to about 2 ms per opening, so the backlog takes
a few chained passes of `DEDUP_PASS_SECONDS`; later passes sign and compare only
new and changed openings. Until a version is signed, workspaces see the
posting's own company name and coverage lookups don't find it by employer and
role. A rollback release that knows only migration 52 refuses to start on the
migrated database.

After the deploy, report which past merges today's rules would not make:

```sh
python -m rolewatch.pilot recheck-merges
```

It compares only the merges into survivors that hold a merge made before this
dedup (one without a `same` decision), and prints how many of those stay and
how many would be reversed, with examples. It changes nothing in the index, but a pair that only its titles or
text tell apart is reversed only when the dedup model also calls it different, so each run makes one model call
per such pair (a few hundred, cents). Each reversal is its own short transaction, rolled back at once without
`--apply`, so the run never holds an opening locked through a model call and can run while the crawl does. The
report leaves out merges only an earlier reversal would bring up again. With the owner's approval, run it again
with `--apply`: reversals commit one by one, so a run the model interrupts keeps the ones it made and a rerun
continues. Each reversal is saved as a `different` dedup decision.
Rolling the release back does not merge the openings again.

When a release changes how role or employer keys are read (`index_dedup.title_role`,
`employer_names.employer_key`), openings signed under the old rule keep their old keys until
they are signed again, so new openings miss them as duplicates. With the owner's
approval, clear `signed_version` on the openings the change can affect, in ID
ranges, outside crawl windows, and sign them right after with a one-off process
running `index_dedup.sign_openings` (the worker alone signs about 1k a minute; until
re-signed, a posting shows its own company and key). An opening whose key changes is
compared again, with the newer openings under its new keys. For the
accent and `(K/M)` / `(m/v)` change (role keys with a non-ASCII letter or a lone `k`
or `v` word, which only an unstripped gender tag leaves):

```sql
UPDATE rolewatch_index.openings SET signed_version=NULL
WHERE id >= :start AND id < :start + 50000 AND state<>'merged'
  AND (role_key ~ '[^[:ascii:]]' OR role_key ~ '(^| )[kv]( |$)');
-- run once per range, :start = 0, 50000, ... up to max(id)
```

### Versioned index board facts

The index version uses the publisher fields in `index_version.POSTING_VERSION_FIELDS`
and the raw fields each board-facts mapping in `boards/facts.py` declares. The reader
revision is the constant `index_version.BOARD_FACTS_REVISION`. Change it only when the
reader's output changes: every change rewrites the board facts of every version, which
takes hours. Board facts live in `version_board_facts`, one row per version, apart from
the posting payloads, so that rewrite stays inside that table. A version without a row
has no saved facts: a trimmed one, or one saved by a release that wrote elsewhere, which
its next sighting fills. A unit test in
`tests/unit/test_board_facts.py` hashes the reader's files and fails on any edit until its
`READER_DIGEST` is updated, so each edit decides whether to bump the revision. The API
and worker activate the revision at startup.
A changed revision also invalidates the location keys used for matching. Until
each posting's keys are rebuilt, it passes the location prefilter and loses any
confirmed-location ranking boost. Each location-key scan rebuilds keys for up
to 50,000 openings, and every hourly reads selection publishes scans until none
are due before it starts the paid reads, which can run for an hour or fail, so a
new revision is caught up at the start of that selection. A catch-up that fails or does not finish records
the urgent stop `index_location_keys_failed`.
A match ranks for at most `MATCH_SECONDS` (300 s). Past that it screens the
candidates it already found and records the stop `index_match_cut` for the
workspace; repeated cuts usually mean the location keys are behind.
The worker refreshes older verified facts in background batches from saved
posting payloads, starting with the current versions of open postings. Until the
batch reaches a version, matching and screening read its board facts from the
saved payload with the running reader, so a reader change never leaves a posting
without its board location. The refresh only saves that work. It uses no source
requests or paid reads.
Check the share of open postings with current board facts and the number of new
posting versions during the first few crawls after deploy.

Keep every file that supplies reader behavior, including the location data, in the
test's `READER_FILES`. When unsure whether an edit changes output, compare the reader
on both trees and replay the same fixtures to check saved board facts and posting
version keys. For equivalent behavior, preserve the active revisions or provide a
migration for existing facts and keys. When saved facts need to change, replay
affected postings through `index_version.read_board_facts` and check that the
resulting facts lead to the expected eligibility decisions. Run the
`posting_facts_board` and `eligibility_check` benchmarks and plan for the refresh.

## Release-specific migration procedures

Use these procedures only for their named schema transitions. For an archive
that crosses several steps, use the current upgrade procedure and check the
applicable steps for preparation, timing, and data effects. Rollback recipes
apply to the documented target schema and release.

| Source → target | Release procedure |
| --- | --- |
| Control 7 / workspace 26 → shared 8 | [Shared workspace storage](https://github.com/pedroheyerdahl/rolewatch/blob/9c497e939ff09145e4005dea2645fd39b36ef5f0/docs/OPERATIONS.md#deploying-shared-workspace-storage). Prepare older layouts with `rolewatch-workspace-schema-v26` first. Rehearse lock capacity and allow a maintenance window for the conversion. |
| 9 → 10 | [Shared worker queue](https://github.com/pedroheyerdahl/rolewatch/blob/d5c7a023385351f371de91aad328a5696c59053c/docs/OPERATIONS.md#deploying-the-shared-worker-queue-schema-version-10). Stop the old worker before taking its queue over. |
| 10 → 11 | [Product feedback](https://github.com/pedroheyerdahl/rolewatch/blob/ff66f1cd0c137f0e3176fd61821cdc17c84cb566/docs/OPERATIONS.md#deploying-product-feedback-schema-version-11). Drain old replicas before upgrading. |
| 24 → 25 | [Screening funnel](https://github.com/pedroheyerdahl/rolewatch/blob/4064dee1959499d2860b5bcc6313a84e2686ec04/docs/OPERATIONS.md#screening-funnel-deploy-schema-version-25). The one-time table rewrite reclaims space after moving assessment profiles. |
| 32 → 33 | [Scoped crawl slots](https://github.com/pedroheyerdahl/rolewatch/blob/a434ef3c9703e4ee6d0cd9a1926424784dfb31b5/docs/OPERATIONS.md#schema-upgrades-and-backfills). A worker from before migration 33 can exit when it next tries to queue a crawl. |
| 34 → 35 | [Versioned index board facts](https://github.com/pedroheyerdahl/rolewatch/blob/40012ec59b6696f15e8e44175692e12c57107c1c/docs/OPERATIONS.md#versioned-index-board-facts). Rehearse the history rekey on a restore and run with index writers stopped. |
| 36 → 37 | [Stored index read digests](https://github.com/pedroheyerdahl/rolewatch/blob/5c2e04ff150333b1812b91b4efa1d38df4bd522c/docs/OPERATIONS.md#hosted-setup). On production the backfill took a few minutes and blocked crawl writes to posting versions until it finished. |
| 45 → 46 | [Shared index cutover](https://github.com/pedroheyerdahl/rolewatch/blob/1dc138f0bc5f19d2991edc039bbec70760f45292/docs/OPERATIONS.md#index-matching). |
| 46 → 47 | [Continuous matching](https://github.com/pedroheyerdahl/rolewatch/blob/714494822763d9954f655844cd5efbf78471800e/docs/OPERATIONS.md#continuous-matching-schema-version-47). The upgrade removes saved schedules. |
| 48 → 49 | [Inbox without runs](https://github.com/pedroheyerdahl/rolewatch/blob/d4be815970b5b19594cbcfb071f216b621b516cc/docs/OPERATIONS.md#inbox-without-runs-schema-version-49). The upgrade clears the saved pause switch. |
| 54 → 55 | Companies to cover. The upgrade moves saved preferred employers into `covered_companies` under their employer key and removes them from search preferences. A rollback release needs the `companies_to_cover` module and its `(55, ...)` entry; it shows no preferred employers. Deploy only after the [employer registry](#employer-registry-and-dedup-recheck) signing backlog has finished (`SELECT count(*) FROM rolewatch_index.openings WHERE state<>'merged' AND signed_version IS DISTINCT FROM current_version` returns 0): coverage reads `openings.employer_key`, so before then named companies look uncovered and discovery looks them up again. |
| 56 → 57 | Compact aggregator leads. Rehearse on a populated restore and stop the old worker and any standalone crawls before upgrading. The migration rewrites the leads table under an exclusive lock and reclaims its old payload storage. |
| 57 → 58 | Incremental location keys. Stop the outgoing worker and let its facts task and any older `facts-backlog` commands finish before enabling matching on the new API. Earlier builds can prune outstanding detail demand after a location read, including a backlog command invoked with a zero ceiling. Start only the upgraded worker and use the upgraded build for post-deploy backlog reports. |
| 58 → 59 | Board facts table. The migration copies saved board facts out of `posting_versions` into `version_board_facts` and blocks crawl writes to posting versions while it copies (minutes on production). Have about 2 GB of free disk for the new table. `posting_versions` keeps its old `board_facts` columns and `posting_versions_read_board` index, unread, until no running release reads them; their space comes back when the table is rewritten. Facts the old worker writes after the copy are read from payloads until the refresh or the next sighting saves them. |
| 59 → 60 | [Watched boards](#cut-over-watched-boards-to-the-shared-index). Drain the old worker before linking historical sightings and moving board reads into the index. |
| 60 → 61 | Guest preview match lease. The API coordinates duplicate matches and worker cleanup respects active leases. |
| 61 → 62 | Store pending ranking alerts on matching runs. The worker saves provider failures before watched-board fallback, and maintenance publishes them to the existing stops table. No backfill. |
| 63 → 64 | Direct identity index writes. The migration turns off `fastupdate` on `openings_identity_keys` and flushes its pending list, under a brief ACCESS EXCLUSIVE lock on the index. Deploy outside the 02:00 and 14:00 São Paulo crawl slots. If the API's migration fails with `LockNotAvailable`, wait until the old worker shows REMOVED, end any session it left behind as described in [Schema upgrades and backfills](#schema-upgrades-and-backfills), then redeploy the API. Then check that a worker is running at schema 64: a new worker stops waiting for the schema after `SCHEMA_WAIT_SECONDS` (180 s), so redeploy the worker if it exited. |
| 64 → 65 | Retired discovery data. Apply only after the posting hand-over of the release before it ran on production (`python -m rolewatch.pilot hand-over-postings --apply`, twice, outside crawl windows). Drops `discovery_leads` and `index_matches`, the old `board_facts` columns and index on `posting_versions`, and columns per-user discovery wrote on `run_steps`, `assessments`, `jobs` and `location_keys`. The API's run-failure query and the onboarding check of the outgoing release read two of them, so admin pipeline and onboarding requests to it can fail until it drains. An earlier release reads them too, so returning to one needs the pre-upgrade backup. The drops are metadata-only, but each takes a brief ACCESS EXCLUSIVE lock, including on `posting_versions`, so deploy outside the 02:00 and 14:00 São Paulo crawl slots and handle `LockNotAvailable` as in the 63 → 64 row. |
| 65 → 66 | Resume the JobTech and Rippling sources that failures paused before their fixes (the JobTech snapshot download, Rippling through the egress proxy). Their next crawl reads them; JobTech's first read is the full snapshot (about 215 MB). No lock beyond a row update. |
| 66 → 67 | Resume the boards a large drop paused for review (about 320 on production, December 14). Their next complete reads hold the drop and then confirm it, as watched boards already did. Drain the old worker and any running `python -m rolewatch.index_crawl` before the API applies it, since old code can still pause a board for review and nothing resumes that pause afterwards. A row update. |
| 67 → 68 | [Shared location reads](#changing-the-screening-policy). The board refresh computes input keys. A new table queues and caches Workday requisitions. Pending description-only replies retain their original keys and charges. |
| 69 → 70 | Shared description texts. Each description moves out of the version payload into `rolewatch_index.texts`, stored once per distinct text as a zstd frame compressed with a dictionary trained on descriptions ([`index_text`](../server/rolewatch/index_text.py)); versions point at it by `description_digest`. Descriptions are cut at 60,000 characters, as workspace jobs are, and a cut version's read key follows. Converting in place writes every version again beside the old rows, so the migration refuses a table over 500,000 versions. On production, reload with [`ops/texts-reload`](../ops/texts-reload/reload.sh), a temporary service built from the repository root (`RAILWAY_DOCKERFILE_PATH=ops/texts-reload/Dockerfile`, with the backup service's bucket variables, `DATABASE_URL` and `PREFIX`). 1) Scale the worker to 0 replicas, then merge (the API's migration refuses on the full table before taking any lock, and the old API keeps serving). 2) `MODE=export`: refuses while the index is being written, then exports the whole table (the backup), the dictionary samples and the board facts of versions in use, reads each back from the bucket and counts it, and writes a manifest last. 3) `MODE=truncate`: refuses without every export artifact or if the index was written since the export began. 4) Redeploy the API (the migration runs on the empty table). 5) `MODE=load`: empties everything an earlier attempt wrote, loads, and fails unless the counts match the export and every opening and listing has its version; after a failure, run it again. 6) Start the worker. Rolling back to 69 restores a schema-69 backup and loads the export with each description put back in its payload. |
| 70 → 71 | Workspace jobs and assessments name shared texts. `jobs.posting` and the posting in `assessments.input` lose their copy of the description and name it by `description_digest`, a foreign key to `rolewatch_index.texts`; a job from the index also leaves its board payload to its index version and keeps only the publisher it was first seen with, and a job the index does not hold has its payload cut to the fields a reader uses. `jobs.posting_published` becomes a plain column the writer fills. One transaction: texts not stored yet are saved, then both tables are rewritten once under an exclusive lock, so the API waits for it (a 4% sample of production took 4 seconds; expect one to three minutes) and the old tables' space returns to the volume. Have free disk for one new copy of both tables. Stop the worker before merging and start it after the API has applied the migration: a release from before it cannot write either table (check constraints refuse a `description` key), and a failed upgrade rolls back whole and can run again. Rolling back to 70 restores a schema-70 backup. |
| 72 → 73 | Workday exact-check observations. Adds a nullable timestamp to shared posting presence so an older board read cannot overwrite a newer exact check. Brief table lock, with no rewrite or backfill. |
| 73 → 74 | Discovery search recovery. Adds nullable fields for pending paid responses and the sources they found. Updates the discovery scope check and preserves historical counts. |
| 74 → 75 | Workday verification holds. Replaces the partial assessment index so maintenance also finds results saved after the older Workday reader exhausted its retries. Builds an index without rewriting assessment rows. |
| 75 → 76 | Legacy billing recovery. Moves old billing-paused runs to screening so the worker can pick them up after each assessment's existing retry time. The upgrade updates run rows only. Use a rollback build that includes migration 76 and per-assessment billing deferrals. |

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
archive date and result, then remove the downloaded dump. For a per-workspace
archive, use the verifier from `rolewatch-workspace-schema-v26` before rehearsing
the upgrade to shared storage.

For a production restore onto a new PostgreSQL cluster, create the
`rolewatch_workspace` role and the [application login](#application-login) as
the database administrator, and make the login the owner of the target database.

```sql
CREATE ROLE rolewatch_workspace NOLOGIN;
CREATE ROLE rolewatch_app LOGIN PASSWORD '...';
GRANT rolewatch_workspace TO rolewatch_app WITH INHERIT FALSE, SET TRUE;
ALTER DATABASE rolewatch OWNER TO rolewatch_app;
```

Have the database administrator install pgvector in the target database. Load
the archive with `pg_restore --no-owner --no-comments --exit-on-error` as the
application login so it owns the restored objects. Keep the archived object
grants enabled. Account for writes made after the backup.

Before starting the release that removes salary-target reuse, run this check
on the restored database. Older-policy assessments can retain their original
profiles. If the archive predates `screening_profiles`, run the
[pre-removal release](https://github.com/pedroheyerdahl/rolewatch/tree/90d3e89cd00b4cb3a78baf0bde541635e24e4a51)'s
schema upgrade first.

```sql
SELECT count(*)
FROM assessments a JOIN screening_profiles p
  ON (p.workspace_id, p.digest) = (a.workspace_id, a.input->>'profile_digest')
WHERE a.input->>'policy' = '2026-12-regular-attendance-and-place-lists'
  AND jsonb_typeof(p.profile#>'{criteria,salary_target}') IS DISTINCT FROM 'null';
```

If the result is zero, continue with the target release. If it is positive, use
the pre-removal release for both the API and worker. Migrate with that checkout
and verify the restored inbox and application history before reopening traffic.
If the database was already migrated past that release's schema, restore the
original archive into a fresh database first. Keep this recovery on the
pre-removal release until a one-time conversion can preserve the original
assessment versions and reviews.

Compare the restored schema with the release you plan to start. For a
per-workspace archive, check the
[shared storage procedure](#release-specific-migration-procedures). Before
running an upgrade that crosses migration 8 on a new cluster, have the same
database administrator give the application login temporary grant authority.
Migration 8 grants `rolewatch_workspace` to the login running it.

```sql
GRANT rolewatch_workspace TO rolewatch_app WITH ADMIN TRUE;
```

If the archive is older than the target release, run
[the upgrade](#schema-upgrades-and-backfills) before starting the API and worker.
After migration 8 commits, remove any temporary authority granted above and the
grant made by the migration. The original membership still lets the application
switch roles.

```sql
REVOKE ADMIN OPTION FOR rolewatch_workspace FROM rolewatch_app CASCADE;
```

Verify an application transaction can switch to `rolewatch_workspace` and read
and write in a workspace. Compare posting links and application history with
the backup, and check that another workspace's rows stay inaccessible.

## Application login

The API and worker connect as `rolewatch_app`. It owns the database, its schemas and tables, so it runs migrations
and control transactions, and workspace transactions still switch to `rolewatch_workspace`, whose policies keep each
workspace to its own rows. It is not a superuser and has no `BYPASSRLS`, so a query that escapes the code's checks
cannot run programs on the database host, read files, alter other roles or reach other databases. The superuser that
created the cluster stays for the backup and for operators. pgvector is not a trusted extension: a migration that
needs a new extension has the superuser install it first.

[`ops/app-role.sql`](../ops/app-role.sql) creates the login and hands it every object the app made. Run it as the
superuser, outside the crawl slots. Each change waits at most 2 seconds for its lock, so rerun it until its last
query returns no rows. Run it again after
creating a table by hand as the superuser, so the app can use it:

```sh
psql -X -v ON_ERROR_STOP=1 -v app_password="$APP_PASSWORD" -d "$ADMIN_DATABASE_URL" -f ops/app-role.sql
```

Keep the password as `ROLEWATCH_APP_PASSWORD` on the `db` service (set it with `--skip-deploys`, so the database
does not restart) and point the API's and worker's `DATABASE_URL` at
`postgresql://rolewatch_app:${{db.ROLEWATCH_APP_PASSWORD}}@${{db.RAILWAY_PRIVATE_DOMAIN}}:5432/<database>`. Check
`pg_stat_activity` shows their sessions as `rolewatch_app`. To go back, point both at the superuser again; the
ownership can stay. A non-superuser is refused once only `superuser_reserved_connections` (3) slots are left, and
`store.connect` waits for a slot as it does for "too many clients". The DB tests connect the same way, as a
non-superuser owner, so code that needs more than owner rights fails there first.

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

A board is one source however its links spell it: Greenhouse, Ashby, SmartRecruiters and Workday ignore the letter
case of a board ID, so their sources are unique by lower-case URL (`sources_board_key`, migration 52, which merged the
1,392 boards registered twice by case and retired the second spelling; deploy it while no Workday file import runs, as
`feed_files.finished_at` shows, since an import from the previous release could still save to a retired spelling). Lever's IDs are case-sensitive.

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
a day after it paused, so a reader fixed since resumes it, then a week after each further failure, and resumes when
that whole read completes; a change feed's windows move its cursor on the way. A board whose provider still answers
404 or 410 at the weekly retry, so gone for over a week, is retired instead: its postings close, it is never read
again, and the daily digest counts it (`index_source_retired`). A feed never retires. To bring a board back, set its `state` to `active`,
`consecutive_failures` to zero and `read_started_at` to NULL. A board read that would close more
than half of what it listed closes nothing until a later complete read leaves out the same postings. A change feed
batch that would do so pauses the feed for review, which clears the failure count, so that source stays paused. To pause registered sources by adapter, stop new
searches and crawl admission and drain in-flight reads before pausing sources by kind. Clear
both `consecutive_failures` (to zero) and `pending_closure` (to NULL).
This keeps the failure retries from resuming those sources. Keep
workspace search admission stopped for a full adapter suspension because new
subscriptions can register active sources. To roll back
a registry harvest, retire the affected sources with origin `harvest`.
To stop new deduplication merges, deploy a worker that skips
`index_dedup.dedup_new_openings`. Reverse affected merges with `index_store.unmerge_opening`.

The slow sites and Workday runs roll: each reads its sites the least recently read in full first, and when the next
slot comes it starts no new sites, reads in flight save what they fetched as partial reads, and the run ends
(`summary->'left_unread'` counts the sites it did not reach). The next run starts with those.

A deploy stops the worker with SIGTERM, then SIGKILL once the service's draining time passes. On SIGTERM the worker
starts no new work, and every crawl stops its reads the same way: reads in flight save what they fetched, without a
step, and the crawl stays running. The next worker takes the crawl over once its lease expires and reads those sites
again, reusing the details they saved. Interrupted searches and assessments release their own claims when they stop,
so the next worker can pick them up immediately. Within 90 seconds the worker logs `worker_drained` with outcome
`saved`, `failed` or `timed_out`. A task killed before it can release its claim recovers after lease expiry. The worker service
needs `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=120`; without it the old container is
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

For a slow save, search the worker logs for `index_crawl_write_slow` and the
`source_id`. The event records each measured phase taking at least five
seconds and gives the total transaction time, including commit and retries.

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

### Index retention

A board read keeps only the raw payload fields some reader uses (`boards.stored_shape`, applied in `collector._normalize`): its board's fact
mapping, the fields read after storage (`boards.STORED_FIELDS`: employer names, publish dates, pay, locations,
employment terms, department and team) and any its adapter's own readers add (`Adapter.stored_fields`). The rest
repeats the description or goes unread, about 400 bytes per version once compressed. A field a mapping starts reading
reaches a stored posting when its board is read again; detail boards re-read known postings at their refresh age.
`test_the_index_stores_every_payload_field_its_readers_use` records each reader's lookups and fails on a field the
projection drops. Versions stored earlier keep their whole payload; there is no backfill, as rewriting every version
would write about 9 GB to reclaim about 1 GB. A later table reload applies it.

Closed openings are trimmed in steps so closed data levels off (`server/rolewatch/index_retention.py`). Matching reads
only open openings, so a search embedding no open opening's current posting uses goes at once. At 14 days closed, an
opening loses the versions no source shows, the saved description reads no kept posting shares, its raw board data and
board facts, and its description past the 2,000-character excerpt dedup compares (`posting.trimmed='excerpt'`): the
version then points at the excerpt, stored as a text of its own. At 30 days, the end of dedup's window, the excerpt
goes and a small record without text stays (`'record'`). At 90 days the opening, the openings merged into it, and every
row naming them are deleted. Each run then deletes the description texts no version, workspace job or saved assessment input names any more. Never trimmed: an opening a workspace job links to or
matches by posting key or identity keys, with its merged openings, and the postings the location benchmark's labels
name (the worker image carries the labels for this). A posting read again under the same version gets its full text
back. Saved reads are kept while any kept posting shares their text, through the `posting_versions_read_digest` index
the embedding pass builds; retention waits for it.

A change to a step's prompt, reply or model gives it a new digest, and nothing reads the old digest's saved reads again
unless `read_reuse.KEPT` carries them or their model reading still matches a current reading digest. Retention deletes
those rows (`retired_reads` in the scorecard) once they are three days old, counted from when they were saved, not from the change that retired them. Only reads
saved less than three days ago are protected; older ones can go at the first sweep after a change. Deleted rows free space inside the table, not on the volume; a table reload returns it.
When changing a prompt, follow the [saved-read reuse rules](AI_WORKFLOWS.md#4-conventions-every-step-follows)
so postings unaffected by the change can keep their reads.

The daily retention check expires cached employer pages after 15 days and records an index retention scorecard. In the worker,
`ROLEWATCH_INDEX_RETENTION=on` enables opening-data deletion. The worker retries `index_retention_failed` the next
hour and reports `index_retention_overdue` when an existing scorecard is two days old.
`python -m rolewatch.index_retention` previews the changes. The CLI's `--apply` removes data regardless of the worker setting.

```sh
ops/prod-sql.sh "SELECT created_at, scorecard FROM rolewatch_index.coverage_scorecards
  WHERE sample='retention' ORDER BY created_at DESC LIMIT 1"
```

The scorecard's `saved_facts_storage` records the
table bytes (heap and TOAST), total relation bytes including indexes, and sampled
live tuple bytes. Compare table bytes with live tuple bytes over several runs after
a large `retired_reads` deletion. The sample estimates tuple bytes before page
overhead, so a table with no reclaimable space still reads a few percent above its
live tuples, and sampling can move the estimate a few percent either way. If a partial
sample finds no live tuples, the estimate is unavailable. Dry runs report current
storage and show the proposed deletions separately.

If the gap persists as the cache refills and the volume needs the space, schedule
`VACUUM (FULL, ANALYZE) rolewatch_index.saved_facts` during a quiet window. Use a short
lock timeout and allow enough free disk for the replacement table, indexes, and WAL.
The rewrite blocks reads and writes on the cache while it holds the lock. Verify
the relation size and volume free space after the rewrite.

### Workday daily file

When a selected listing lacks a reliable hiring area, the Workday crawl checks
its exact public page. Only the Workday scope drains `rolewatch_index.workday_details`.
It handles up to eight requests at the start of a rolling crawl, between sites
at most once a minute, and on idle ticks. It honors per-IP cooldowns. A check
leases a version for two minutes and releases its database connection before
HTTP. A mismatch or failed read retries after 15 minutes, up to three attempts.
A refused request counts as an attempt. Waiting for an existing cooldown
does not. After three failures, the job stays outside the automatic inbox.
Workspace maintenance requests another check after a six-hour cooldown while
the listing remains open and an automatic assessment is waiting for it.
A successful page serves every account for 15 days or until the board reader
changes.

Workspace maintenance rechecks held assessments when a verified page arrives or
the listing changes. It finds replacement versions by native posting key.
The crawler drops requests whose source versions disappeared and emits
`workday_detail_version_missing`. Identify active requests by
`due_at IS NOT NULL` and exhausted requests by `failures >= 3`. Check the worker's
Workday scope and `workday_detail_failed` events when diagnosing failed reads.
Pausing the Workday scope also pauses collection of these pages.

With `ROLEWATCH_WORKDAY_FEED=on` on the worker, it imports Stapply's CC0 Workday file (about 1.1M postings, published
daily at about 14:30 UTC) once per new file. Each worker checks the manifest at most hourly, pins the file by its hash in
`rolewatch_index.feed_files`, and downloads and imports it in a process of its own (inside the worker it would share one CPU core with
the crawl and screening). The claim is a lease the worker renews each minute; a worker killed outright, or unable to
reach the database to release it, lets it lapse after 10 minutes. A worker renews, releases and finishes the file only while
its lease is still the current one, and stops its import when another worker has taken the lease over. A deploy stops that process and releases the claim. The next worker resumes after the last
saved row group (`feed_files.saved_groups`), checking again every minute while another worker still holds the file. The import saves each row under its Workday site, registering sites the index lacks with origin
`workday_feed`. A posting is identified by its requisition, as our own detail read keys it. A newer row also
replaces the text of a posting our own reads saved, since scheduled Workday reads leave the sites the file covers. A
sighting older than the index's last sighting changes nothing, and a file never reopens a posting our own reads closed.

A present posting its site's rows leave out becomes a closure candidate (`posting_presence.feed_missing_since`), unless
our reads saw it after the file's snapshot. Each file that reads the site and leaves it out counts a miss
(`feed_misses`, once per file even when an import resumes), and the third in a row closes it. A newer file that lists
it reopens it, keeping its saved text when the row has none; any sighting resets the count. A site whose rows would
leave out more than half its present postings counts as not read that day. Candidates are checked on demand: those
that pass a workspace's cut or sit in an inbox become due (`check_due_at`). A complete board read reconciles its
candidates together. Exact page checks for due candidates run alongside the board reads and skip candidates already
settled when their turn comes. Until checked or closed, a candidate stays visible, and its job
card shows "may be closed". A board we fail to read flags nothing: until a read says otherwise, its jobs count as
open. An application whose posting closed shows the date the index closed it. The Workday run leaves out the sites the file read within three days (an import can land a day after its snapshot).

Stops: `workday_feed_failed` (urgent) when an import fails, which releases the file so the next hourly check resumes
it; `workday_manifest_unavailable` (digest) when an hourly check cannot read the manifest; `workday_feed_stale` when no file finished in 48 hours; `workday_checks_overdue` when a due check waits over two
days; `workday_sites_blocked` (checked whether the file is on or off) when a site outside the file goes 36 hours, three slots, without a complete read. Cloudflare challenges about 90% of our Workday requests, so it normally means the sites wait on Cloudflare's verified-bot review (BotBase, submitted 2026-12-12); a paused Workday scope or failing reads show here too. To roll back, set `ROLEWATCH_WORKDAY_FEED=off`: the importer stops, and candidates stay
open until our reads check them. Postings the file closed stay closed until our reads or a file see them again.

To count what a file would add, or import one by hand:

```sh
uv run --directory server python -m rolewatch.workday_feed path/to/workday.parquet --dry-run
```

Pin dated Workday files with references from the same period into a new directory. The eval compares membership, descriptions,
boards, churn and checked drops. If the dates do not overlap, membership is unavailable and the report still shows
file churn and checked drops. Use the weekly audit or licensed samples for current index coverage.
Pinned `user_finds` samples remain readable. Per-user discovery no longer supplies new references.

```sh
uv run --directory server python -m rolewatch.evals.targets.workday_feed --pin data/evals/workday-feed/dec9 \
  --references-from path/to/pinned-panel.json 2026-12-09=path/to/workday.parquet --checked checked-drops.json
uv run --directory server python -m rolewatch.evals workday_feed --dataset data/evals/workday-feed/dec9
```

To try a crawl change quickly, crawl a chosen subset now. It runs as its own
run beside any scheduled crawl, saves into the index like one, skips the
extractor coverage step a full crawl starts with, and prints read and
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

Compare the Railway volume chart, PostgreSQL database bytes, WAL bytes, and
largest table sizes with last week. Use the volume chart to check remaining
disk capacity. The report lists the 10 largest tables across `public`,
`rolewatch_control`, and `rolewatch_index`, identified by schema and table
name. Each table's total includes its indexes, TOAST, and auxiliary storage.
The report also includes estimated live and dead rows and recorded autovacuum
activity.

Use [worker heartbeats](OBSERVABILITY.md) to track retirement of obsolete
assessment input. Autovacuum usually makes freed space reusable inside
PostgreSQL. Filesystem usage can stay flat after rows are removed and vacuumed.

## Workspaces

To approve the first admin before anyone can reach the Admin page, point
`DATABASE_URL` to the pilot database and run this command. Upgrade an
existing pilot database before running it with a new release.

```sh
python -m rolewatch.pilot allow person@example.com
```
