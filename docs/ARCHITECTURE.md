# Rolewatch architecture

Rolewatch reads job sources into one shared index and matches each workspace's
search against it. A separate LangGraph workflow assesses matched openings against the candidate’s
experience and search preferences. [AI workflows](AI_WORKFLOWS.md) holds each
model step’s contract, its tooling, and the benchmark a change to it must pass.

## Collection and assessment

A run refreshes the workspace's watched boards and then matches the shared job
index. Both paths feed the same screening workflow.

Each full boards crawl of the index is a refresh. When one finishes, the
worker queues one search for every active account, so new openings reach
inboxes twice a day without a schedule. Saving changed search preferences, or
the first preferences, queues a search at once. An account is active unless it
has not signed in or saved anything for 14 days; it
matches again at the first refresh after it returns. A queued search that has
not started covers any refresh that finishes while it waits. Refresh searches
are ordered by the refresh time and have priority over other queued runs.
Collection that already started can resume after interruption.

### The shared job index

One [crawl](../server/rolewatch/index_crawl.py) reads every registered source
into `rolewatch_index` for all workspaces: boards in the two daily slots, slow
sites and Workday in rolling runs that carry unread sites into the next run. Sources are ATS
boards, employer careers sites with job markup, Workday tenants, and public
employment-service feeds. Harvests and the [source discovery
agent](../server/rolewatch/source_discovery.py) add sources. Discovery looks
for sources, never for jobs, because a source it adds is read on every crawl
after. It first looks up preferred employers that no registered source names and
employers the coverage audit missed, then searches the open web within a daily
budget. A preferred company saved in Settings is read with the other sources once
that lookup finds a careers site Rolewatch can read.

The crawl keeps one opening per job across boards and feeds, a version for each
content change, and closes an opening only after a complete read no longer
lists it or its detail page is confirmed gone. Aggregator ads are leads that point at the employer's own posting.
Each new version gets board facts from its fields, an embedding, and, on an
hourly schedule within a daily budget, a Batch location read of its
description. Every saved read serves all workspaces.

### Shared job index

The worker crawls registered job boards, employer sites and national change feeds twice a day into
`rolewatch_index`, one opening per job however many sources list it (see
[job index crawls](OPERATIONS.md#job-index-crawls)). Workday is read two ways: Stapply's CC0 daily Workday file adds
and refreshes postings, and our own paced Workday reads cover the sites it misses and check the postings it drops when a workspace needs
them. A posting the file drops three days in a row closes until a file lists it again.

### Index matching

The [match step](../server/rolewatch/index_cascade.py) first leaves out
postings whose saved location keys rule out the search's work modes and
residence, ranks the rest against the Search Brief (openings whose facts
confirm the search rank a little ahead of equally close ones), checks ranked pages against the saved settings using
the index's saved facts, and keeps the `MATCH_CANDIDATES` best-ranked openings
that continue. The index's facts scan saves those keys once per posting
version by running the location rules over its facts. Unknown facts never
exclude at this step. Ranked openings still unread go to the front of the
location reads. Each run evaluates the
same free stages over the whole index. Only candidates without a current
assessment go through title triage and screening, so a repeat run pays only for
openings that newly entered the set, candidates whose posting or profile
changed, and assessments due a retry. A matched opening becomes a workspace job
linked to its index opening, and the index decides when it closes.

### Watched boards

Users still add boards to watch. A run reads them in full, groups exact
requisitions across boards, and refreshes applications listed on a watched
board so the inbox can confirm when a listing closes. An application found
through the index closes when its index opening closes.

Adapters retain provider payloads and map advertised worksites, applicant
locations, workplace mode, employment and pay into source fields. The assessment
considers these fields alongside the posting description. Every source produces
the same posting fields. Screening applies them without regard to the source. `board_facts` in `boards/facts.py` maps every adapter's saved payload to the
posting facts record, and screening reads it first.
[Pipeline and boundaries](AI_WORKFLOWS.md#3-pipeline-and-boundaries)

Postings from different sources can resolve to the same opening through the ATS
requisition or exact application URL. The inbox groups ads with equivalent
evidence and lets the user choose which posting to act on. Failed reads and
drops in search ranking preserve the last known state.

### Evidence-based screening

The [LangGraph workflow](../server/rolewatch/graph.py) is a funnel. Fact stages run
from the cheapest to the most open-ended: the job board's own fields, the public
application form, the description, and, only when a setting still needs it, research
on the employer's own pages. After each stage, `check` in `eligibility.py` compares
the facts read so far with the saved settings in code. A clear conflict publishes the
exclusion at that stage. A conflict on a fact the description also reads (location,
pay, employment type, payroll, headquarters) first waits for the description, which can
offer another option, a broader hiring area or the candidate's own pay range. A remote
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
Needs review. The inbox defaults to **Recommended** order. **Recent** sorts by
posting date.

Watched boards batch unseen titles against the Search Brief and cache decisions for titles on the latest complete listing. Only clearly off-target titles are filtered for new openings. Workday applies this filter before fetching details. Profile-only changes reuse grounded exclusions that depend on the posting and search preferences.

Saving search preferences updates the brief for subsequent collection. The
worker uses the latest saved profile when it checks an opening. For an
opening awaiting a decision, changes to the posting, profile, search
preferences, or policy can queue a new assessment. Switching models alone
preserves assessments and title decisions whose inputs still match. A full search can
also recheck open inbox jobs assessed automatically under an older policy,
even if matching does not return those jobs again. The inbox labels and
keeps the previous result visible while a recheck is pending, failed, or
cancelled. Experience answers also inform future assessments. Application
decisions have their own history.

Each workspace has a daily screening allowance for title triage, follow-ups,
and retries. First assessments take priority over rechecks, including after
an edit to search preferences. Each run has its own daily allowance for
rechecking jobs with an earlier screening result. At that limit, pending
rechecks wait until the next UTC day and new searches can still start.
Title triage keeps each completed batch's decisions if a later model reply
fails. The board's run step records title-triage calls, reported tokens, and
failed batches.
At the workspace limit, known openings still refresh and untriaged titles
wait for the next board refresh. An assessment that still needs to confirm a
mandatory requirement waits for the allowance to reset. The inbox's matching
status says when deferred assessments resume, and the admin panel shows each
pass's wait reasons. If the main assessment uses the last call, optional pay or
eligibility evidence can remain unconfirmed. Users don't start, pause or cancel
matching; the admin can cancel a stuck pass, and the next index refresh matches
the account again. A run paused for provider billing, and a failed preferences
update, resume at the next refresh.
[Pilot usage](OPERATIONS.md#pilot-access-and-usage)

## Service boundaries

Next.js serves the web app and forwards API requests to FastAPI. FastAPI reads
and writes workspace data in Postgres, calls OpenAI for résumé import, search
suggestions, and skill analysis, and sends invitation emails through Resend.
A separate worker collects postings, runs assessments, and saves run
steps and assessment results in the same database. It also sends invite
request alerts from the database through Resend.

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
claim records the worker, a unique claim ID, and a 30-second lease. The worker
renews its leases every five seconds from a heartbeat thread of its own, so a busy loop
never lets them lapse. Any worker can recover an expired claim.
Collection resumes from committed run steps. An assessment restarts from its
saved input and may repeat provider calls. The last assessment attempt starts
alone in its process. An expired lease on that attempt marks the assessment
failed and settles the run. Writes verify the claim under a key share lock on
the run, so cancellation and recovery wait for them while the heartbeat can still
renew the lease of a batch slower than the lease, and a replacement worker can
resume while an expired worker unwinds.

A worker can collect in up to six workspaces at once, with one collecting run
per workspace, and screen up to twelve assessments concurrently. The collection
limit applies to active runs. The queue holds refresh searches when all slots
are busy. Screening
can start after its run leaves collection, including while a newer run is
collecting in that workspace. A claim batch takes one eligible assessment per
workspace before taking a second. Between batches, the longest-waiting
workspaces get the next slots. Within each workspace, first assessments precede
rechecks.

Every five seconds, maintenance reads the latest index refresh and opens a
workspace transaction for each active account it has not matched yet. A locked
workspace waits for the next pass instead of delaying the others, and queuing a
refresh search also resumes screening that waited on billing and retries a
failed preference update. A rescreen yields between batches when maintenance
has queued a refresh search. The same pass recovers expired work
and releases deferrals when screening allowance is available. Input retirement
and heartbeat counts run per workspace. A worker claims each invite request
alert before calling Resend, and retries reuse the request's idempotency key.

All workspaces share one set of PostgreSQL tables. Composite keys keep posting,
run, assessment, and decision IDs scoped to their workspace. For each workspace
transaction, `store.db()` sets the workspace ID and assumes the
`rolewatch_workspace` role. Row-level security scopes reads and writes, and
inserts default to that workspace ID. Both settings expire at the transaction
boundary so pooled connections can serve another workspace.

The local workspace has a fixed ID. Hosted requests resolve the verified WorkOS
subject to a workspace in `rolewatch_control.workspaces`. Admission, the admin
page, invitation alerts, and worker queue claims use explicit control transactions.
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
