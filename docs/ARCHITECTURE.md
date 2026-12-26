# Rolewatch architecture

Rolewatch reads job sources into one shared index and matches each workspace's
search against it. A separate LangGraph workflow assesses matched openings against the candidate’s
experience and search preferences. [AI workflows](AI_WORKFLOWS.md) holds each
model step’s contract, its tooling, and the benchmark a change to it must pass.

## Collection and assessment

A run matches the shared job index through one screening workflow. It reads no
source itself.

The shared index schedules two full board crawls per day. When a full crawl
finishes, the worker queues matching for active accounts with saved search
preferences. Saving preferences for the first time or changing them queues
matching immediately.

Sign-ins, workspace page access checks and changes count as activity. After
three days without activity, queued searches and assessments wait and routine
workspace maintenance pauses. The local workspace stays eligible for background
work and discovery without recording activity. Blocked workspaces are excluded
from both.

When a returning user is due for matching, the worker queues a requested search
or promotes a scheduled search that has yet to start. Requested searches go
first, followed by unstarted scheduled searches in refresh order. An earlier
search can cover a refresh that finished before collection started. If it ends
before matching, a newer refresh can queue its own search. Interrupted
collection can resume.

### Shared job index

Harvests and the [source discovery](../server/rolewatch/source_discovery.py)
register sources for all workspaces. Discovery first looks for careers sites
for companies users asked to cover that no active source lists, and for
employers missed by the coverage audit. It then searches the wider web for
roles and hiring areas in the saved preferences of accounts with activity in
the past fourteen days. This longer window helps discovery find sources for
people who are away while their own matching and screening wait.
The company lookups and demand-driven searches share a daily budget.
A source joins the registry after Rolewatch verifies that it can read it.

The [index crawl](../server/rolewatch/index_crawl.py) reads registered sources
into `rolewatch_index`. Slow sites and Workday tenants have separate rolling
crawls that carry unread sites into the next run.
The index also reads public employment-service feeds. Aggregator ads point to
the employer’s posting. The index keeps one opening across sources and a version
for each content change. [Job index crawls](OPERATIONS.md#job-index-crawls)

A complete listing that omits an opening, or a confirmed missing detail page,
can close a posting. For Workday, Stapply’s CC0 daily file adds and refreshes
postings. Rolewatch’s rolling Workday crawl also covers tenants the file misses.
A posting the file drops three days in a row closes until a file lists it again, and
Rolewatch checks a dropped posting directly with Workday when a workspace needs it.

The daily file can omit the requisition country and parts of the description.
When an indexed Workday listing has no reliable hiring area, the index defers
location filtering and the code location check for that version. A request for the
complete posting queues its version once in `rolewatch_index.workday_details`.
The Workday crawler checks the exact requisition and shares its public fields
for 15 days. Assessments wait outside the inbox and previews skip pending
postings. If verification exhausts its retries, the listing stays held.
Workspace maintenance follows the native posting key to the current listing
when the saved version disappears or is replaced. A verified page applies only
to the source version that was checked. Later searches can use it until it expires.
The feed vendor’s inferred country never becomes employer evidence.

Each new version gets facts from the board's fields. Workspaces reuse the
results of [index location checks](OPERATIONS.md#index-facts) and
[screening location reads](AI_WORKFLOWS.md#33-the-funnel).

### Index matching

The worker [fills missing embeddings](../server/rolewatch/index_crawl.py) for
open postings on its own schedule. The [match step](../server/rolewatch/index_match.py)
reuses Search Brief embeddings when the inputs and model match. For each
search, it considers the whole open index. It sets aside openings the workspace
has already decided on and uses saved location keys to remove postings that
conflict with the search's work modes and residence. The facts scan shares
identical key lists and refreshes affected keys when the rules or saved
evidence change.

Matching ranks the remaining openings against the brief. Confirmed location
evidence gives an opening a small boost, and openings without embeddings
follow the ranked pool. It checks pages in that order against the saved
settings using board facts and any saved description reads. The ranked
selection stops at the [configured cap](OPERATIONS.md#index-matching). Matching
flags ranked candidates that need further detail reads.

The [workspace matching step](../server/rolewatch/index_cascade.py) keeps
reusable assessments. Candidates that need screening can go through
[title triage](AI_WORKFLOWS.md#51-title-triage) first. The worker records
matching failures on the run so its status can reflect incomplete work.
A ranking deadline keeps the candidates already found and reports a partial run.
If matching saved no usable work, its step records a timeout and the run does not
advance the inbox's last matching time or complete first-search onboarding.
A search that finishes with no matches still counts as complete.

### One job per opening

The index decides which postings are the same job. A workspace has at most one job
per opening (`jobs.opening_id`), which holds its link, its screening result and the
person's decision. The opening owns the posting and whether it closed, so a merge in
the index joins the copies in every workspace. A job that is not decided keeps only
the few posting fields its card reads.

### Covered companies

A company to cover is a preference over the index. It names the company by its
registry key, and by its board when the user gave one or covered it from a
supported job link. Its open openings that pass the saved settings join the
workspace candidates beyond the ranked cutoff. Adding one queues matching.
Removing it stops showing the undecided jobs only it kept. Applications and
jobs also found by ranking continue to follow the shared opening.

Adapters retain provider payloads and map the title, places, description and any
pay a board publishes as words into the same posting fields for every source.
`board_facts` in `boards/facts.py` is the one reading of a payload's locations,
work mode, employment and pay. Screening reads it first, alongside the
description, and a job's card takes its work mode and pay from it.
[Pipeline and boundaries](AI_WORKFLOWS.md#3-pipeline-and-boundaries)

Postings from different sources can resolve to the same opening through the ATS
requisition or exact application URL. A board can still list one
job several times, once per country say, each its own requisition. The inbox shows
the copies with the same employer, role and text, whatever posting date the text
states, as one card, keeps an on-site or hybrid job apart in each place, and lets the user choose which posting to act on. A
decision on one copy takes the others out of review, except that skipping a copy
that does not hire where the person lives leaves one that does. Failed reads and
drops in search ranking preserve the last known state. Each job carries whether its
opening is still open (`jobs.live`), set where the index opens and closes openings,
so the inbox does not look every opening up.

A job saved before the index existed has no index version. Only the ones a person
decided on remain, as history. One a person reopens reads the version its
opening shows now.

### Evidence-based screening

The [LangGraph workflow](../server/rolewatch/graph.py) is a funnel. Fact stages run
from the cheapest to the most open-ended: the job board's own fields, the public
application form, the description, and, only when the employer-location setting
still needs it, headquarters research on the employer's own pages. After each stage, `check` in `eligibility.py` compares
the facts read so far with the saved settings in code. A clear conflict publishes the
exclusion at that stage. A conflict on a fact the description also reads (location,
pay, employment type, payroll, headquarters) first waits for the description, which can
offer another option, a broader hiring area or the candidate's own pay range. When only
that broader area keeps the opening, a second narrow read confirms the passage invites
applicants from there and is not a perk or a slogan. A remote
label does not settle a remote-only search until the application form is read, since the
form can require office days. Each fact stage saves what it read per
posting version for every workspace and the job index, so a posting's description is
read once, and a settings change re-runs `check` and the fit step without reading again.

The fit step runs last, for openings that pass every check. It judges what needs the
candidate's profile: whether the primary work is the target work, declined duties,
required languages, and qualification conflicts. A required skill the user lacks is
flagged on the card and never hides the opening. A fit exclusion is
confirmed against its quoted passage by a second model call. Every quote is checked
against its source and every cited profile fact must exist. Each unresolved setting
is listed on the card with its cause under Things to confirm; uncertain openings stay
in the inbox, and only a clear conflict screens one out.
When an otherwise credible match hinges on missing experience with a core
requirement, the completed assessment can include one reusable profile question.
Answering it saves editable profile evidence and rechecks open jobs waiting
on that experience, including assessments that finish with the same question
after the answer is saved. The requirement quote is checked against the posting.
The inbox shows separate verdicts for role, requirements, location, and pay.
Missing evidence stays marked as unclear. The inbox shows screened openings
awaiting a decision, including openings with unresolved fit and jobs the user
restored. Openings with an open question or unconfirmed location are marked
Needs review. The inbox defaults to **Recommended** order: after the fit
step keeps an opening, a small rank step scores 0 to 100 how much the person would
want it from the brief. An opening that scores too low is screened out. The inbox
fuses that score by rank with how close the title is to the nearest target title,
computed in the query with `pg_trgm`, so an opening still waiting for its score is
placed by its title. **Recent** sorts by posting date.

Matching batches unseen titles against the workspace's Search Brief and caches those decisions. Only clearly off-target titles are filtered for new openings. Profile-only changes reuse grounded exclusions that depend on the posting and search preferences.

The [screening module](../server/rolewatch/screening_runs.py) decides which work a
preferences save queues in the same transaction as the save. Ranking uses the
whole brief. Only changes to screening inputs also queue a pass over open,
undecided jobs. A search retries cancelled checks and hands its queued assessments
to screening as soon as collection ends. The screening worker reuses saved model
replies and puts fresh checks ahead of rechecks within each priority. When a
deploy changes the screening policy, the worker queues one such pass in each account that shows a
result decided under the earlier policy. A rank-only change reuses a completed
screening decision when its posting, board evidence, and screening profile
still match. Postings with a readable application form or an employer-location
filter run screening with saved model replies so external evidence can be
checked again. Only decisions that keep the opening reach the preference scorer.
Switching models alone preserves assessments and title decisions whose inputs
still match. A material change replaces the job's desired check and revokes
the older check in one transaction. The inbox keeps the last published result
visible during a recheck and after a failure or cancellation, subject to
location and job status. Application decisions have their own history.

The [worker](../server/rolewatch/worker.py) owns batch transactions and runs
the graph. It binds the claim once. [Provider usage](../server/rolewatch/paid_usage.py)
checks that claim when reserving spend or before switching to the index budget
for a shared read. `finish_assessment` verifies the claim and the job's desired
version before publishing the result, settling the run and notifying the inbox
in one transaction.
A card shown after the last fit attempt fails follows the same path.

Screening uses the [inference budgets](OPERATIONS.md#daily-inference-ceiling).
First assessments take priority over rechecks. The inbox shows when deferred
assessments resume, and Admin shows why a pass is waiting. See [title triage](AI_WORKFLOWS.md#51-title-triage) for its cache and failure behavior.
Optional pay and eligibility evidence can remain unconfirmed at a limit. Users don't start, pause or cancel
matching; the admin can cancel a stuck pass, and the next index refresh matches
the account again. A billing refusal defers all of the account's queued
assessments until the provider's cooldown ends, except those of a run still
collecting. The next refresh retries a failed preferences update.
[Pilot usage](OPERATIONS.md#pilot-access-and-usage)

## Service boundaries

Next.js serves the web app and forwards API requests to FastAPI. FastAPI reads
and writes workspace data in Postgres and calls OpenAI for résumé import, search
suggestions, and skill analysis. A separate worker collects postings, runs
assessments, and saves run steps and assessment results in the same database.
It also sends the first-matches email and stop alerts through Resend.

```mermaid
flowchart LR
    Browser --> Web[Next.js]
    Web --> API[FastAPI]
    API --> DB[(Postgres)]
    API --> OpenAI
    API --> Resend
    DB <--> Worker
    Worker --> Resend
    Worker --> OpenAI
    Sources[Boards, careers sites and feeds] --> Worker
    Worker <--> Index[(Shared job index)]
    Worker <--> Discovery[Source discovery]
    Discovery <--> Search[Exa search]
    Worker <--> Graph[LangGraph assessment]
```

## Recovery and isolation

The worker claims collection and assessment independently in Postgres. Each
claim records the worker's owner ID and a unique claim ID. A worker holds an advisory lock on its owner ID
for its whole life, on its slot session, so its claims stay valid exactly as long as that session lives, with
nothing to renew. Recovery requeues the claims of an owner whose lock no session holds (`store.owner_gone`), which
covers a worker killed outright, a lost database connection and a replacement worker's start alike. Crawl runs are
owned the same way.
Collection resumes from committed run steps. An assessment restarts from its
saved input and may repeat provider calls. A final attempt runs alone in the
assessment pool while collection and maintenance continue. If that attempt is recovered too, the worker marks the
assessment failed and settles the run. Writes verify the claim under a key share lock on
the run, so cancellation and recovery wait for them, and a replacement worker can resume while the old one unwinds.
Fact reads and screening replies are claimed with a session advisory lock outside any transaction, so no
transaction stays open across a model call.

The worker's background jobs (crawls, facts, embeddings, dedup, the Workday file, harvests, closure audit,
retention, source discovery, emails) run from one registry in `worker.background_jobs`, each on its own schedule. A
job that raises logs its stop (`background_job_failed` unless it names its own, such as `index_crawl_failed`) and
runs again after at least a minute; it never ends the worker. A claimed run or assessment that raises still ends
the worker, since its claim would otherwise stay owned by a live process.

A worker can collect in up to six workspaces at once, with one collecting run
per workspace, and screen up to twelve assessments concurrently. User-requested
searches take the next available collection and screening slots ahead of
background work. A request promotes a scheduled search that is still waiting.
Matching also brings forward queued checks for its matches. Those checks keep
their original run and its inference tier, as well as their attempts and retry
times. Guest previews and requested searches started before the first useful
search completes use Standard. Later searches can still move to the front of
the queue on Flex. Screening can start after its run leaves collection,
including while a newer run is collecting in that workspace. Within each
priority, the worker shares slots across workspaces and screens new jobs before
rechecks in the same workspace. A final attempt gets the priority boost when
the screening pool is idle and the attempt can run alone. If a superseded
assessment version becomes current again, it keeps its saved retry delay.
Replay honors that delay too. Each check records its place in the queue when it
is queued: whether someone asked for it, whether it is a recheck, and when its
run was created. A pick reads the first few of each kind per active account from
one index, so its cost doesn't grow with the queue.
A revoked final attempt uses up the last retry for that version.

Every five seconds, maintenance reads the latest index refresh and opens a
workspace transaction for each active account it has not matched yet. A locked
workspace waits for the next pass instead of delaying the others, and queuing a
refresh search also retries a failed preference update. A rescreen first decides each check it
queues from saved fact reads and step replies, refusing any paid call. A check that
needs a paid read or reply goes back to the queue, behind first screenings. A
rescreen yields between batches when a new search is waiting. The same pass recovers expired work. Heartbeat counts
run per active workspace. A replaced check loses its saved input in the transaction that replaces it.
A worker claims each email before calling Resend, and retries reuse the same idempotency key.

All workspaces share one set of PostgreSQL tables. Composite keys keep posting,
run, assessment, and decision IDs scoped to their workspace. For each workspace
transaction, `store.db()` sets the workspace ID and assumes the
`rolewatch_workspace` role. Row-level security scopes reads and writes, and
inserts default to that workspace ID. Both settings expire at the transaction
boundary so pooled connections can serve another workspace. Control transactions
run as the login that owns the schema, `rolewatch_app`, which is neither a
superuser nor `BYPASSRLS` ([application login](OPERATIONS.md#application-login)).

The local workspace has a fixed ID. Hosted requests resolve the verified WorkOS
subject to a workspace in `rolewatch_control.workspaces`. Admission, the admin
page, and worker queue claims use explicit control transactions.
The worker binds a workspace before it handles any workspace data. Provider
reservations read shared usage totals and active workspace counts while still
writing usage for the bound workspace.

Local Compose exposes web, API, and database ports on loopback. The web container
rejects résumé uploads larger than 5 MB before forwarding requests to Next.js.

## Hosted deployment

The web service is the public HTTPS entry point. The API, worker, and Postgres
run on Railway's private network. The API and worker share a dedicated PostgreSQL
database. Hosted web requests return 503 when WorkOS mode is disabled.

The API pre-deploy command and the Compose migration service run the same
migration command before application startup. The API and worker check the shared schema
version at startup. A separate service backs up hosted Postgres daily.

See the [operations guide](OPERATIONS.md) for hosted setup and maintenance.
