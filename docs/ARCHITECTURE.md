# Rolewatch architecture

Rolewatch uses an AI agent to find openings beyond the boards it already watches.
A separate LangGraph workflow assesses verified openings against the candidate’s
experience and search preferences. [AI workflows](AI_WORKFLOWS.md) holds each
model step’s contract, its tooling, and the benchmark a change to it must pass.

## Collection and assessment

Full searches combine watched-board refreshes with agent-led discovery. Both
paths feed the same verification and screening workflow.

An explicit search request or a due schedule slot creates a run. The scheduler
checks slots independently of collection. A due slot creates one run, which
stays queued until a collection slot opens for its workspace. Older scheduled
starts have priority over other queued runs. Collection that already started
can resume after interruption.

### Adaptive discovery

The [discovery agent](../server/rolewatch/discovery.py) starts from the Search
Brief, which describes the work the candidate wants. Each step sees earlier
queries, their results, and each lead’s status. The model chooses the next
queries across hiring boards and the open web, or narrows a search to an employer
site it has already found. It can also select leads to inspect and request
employer postings for Jobgether offers. Jobgether republishes other employers’
jobs, so its offers are leads and the employer’s own posting is the opening. The worker runs independent Exa searches
in parallel within a per-run budget. Full searches also check Hacker News Jobs.
[Discovery limits](../server/rolewatch/config.py)

Later queries can cite recent application and skip decisions to refine discovery.
A resumed run reuses the feedback saved with its discovery progress. If a
feedback step yields no usable query, the worker continues from the Search Brief.
A planner refusal or invalid reply is recorded as an empty step and the worker
continues planning within the run's limits. If the planner never returns a
valid reply, the discovery step records a failure. The worker saves a normal
stop before finalizing discovery so a resumed run can finish without planning again.
The Search Brief and posting evidence govern screening.

### Source verification

The worker confirms that a lead is an active opening before it enters screening.
It refreshes watched boards and groups exact requisitions across discovery paths
into one verification pass per board.

For custom web leads, the page reader checks the cited job text and follows
employer careers links and redirects to verify the exact opening. Full searches
and scheduled board updates rotate through preferred companies and reuse verified
careers links. Board watches come from explicit user actions. The
tracked-application refresh rechecks postings with a supported ATS URL or a
previously verified ATS board origin.

Adapters retain provider payloads and map advertised worksites, applicant
locations, workplace mode, employment and pay into source fields. The assessment
considers these fields alongside the posting description. Every source produces
the same posting fields. Screening is meant to apply them without regard to the
source, and two source-specific rules remain in it for now. `board_facts` in
`boards/facts.py` maps every adapter's saved payload to the posting facts record,
and nothing in screening calls it yet.
[Pipeline and boundaries](AI_WORKFLOWS.md#3-pipeline-and-boundaries)

Postings from different sources can resolve to the same opening through the ATS
requisition or exact application URL. The inbox groups ads with equivalent
evidence and lets the user choose which posting to act on. Failed reads and
drops in search ranking preserve the last known state.

### Evidence-based screening

The [LangGraph workflow](../server/rolewatch/graph.py) first checks whether
structured posting facts establish a conflict. When the posting needs
interpretation, the model assesses the actual work and requirements using the
candidate’s saved work history, education, certifications, languages, and manual
facts. It also interprets ambiguous location and pay terms. The workflow checks
that each quote appears in its source and each cited profile fact exists.
A qualification exclusion needs a second check of the mandatory requirement
and the cited profile facts. Code compares published pay with the candidate’s
minimum. A pay cap inferred from posting text needs a second model check before
it can screen out an opening.

If relevant location eligibility remains unclear, the workflow can look up
more evidence about where the person can work or where the employer is based.
The worker and screening benchmark invoke the same graph. Luna runs by
default. With Jev enabled, the graph checks for a grounded exclusion first and
otherwise continues through Luna. When a daily allowance prevents Luna from
finishing, the worker saves the Jev result for the current version and queues a
retry on that version. Saved results identify their route and producing model
when a model was used.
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

Luna and Jev use the same saved screening criteria and the same rules for
applying grounded findings. They assess the opening’s primary work and check
explicit must-haves independently. Location
exclusions require evidence that the candidate cannot use any allowed work
arrangement. An empty preference allows remote, hybrid, and on-site work.
Screening considers the full set of locations advertised for an exact Ashby or
Lever opening marked remote, along with any alternative arrangements in the
posting. For a remote opening, a complete structured applicant-country list
or an advertised label that explicitly pairs remote work with countries
can establish that the candidate lives outside the hiring area. The
description can establish a compatible option. For remote-only searches,
screening can distinguish a scoped remote option from separately listed offices.
It can also use a single structured country when the exact description
independently confirms a fully remote offer. An unscoped label such as `United States - Remote` can
trigger research. That research can read required hiring-eligibility questions
from the exact opening's public application form on Ashby, Greenhouse, or
Lever. These public form reads also work without Exa. Unavailable and incomplete forms supply
no exclusion evidence. A second model check verifies a form-backed restriction
against the complete form and the exact posting. A hybrid or on-site arrangement advertised for the whole opening
conflicts with a remote-only search unless the employer advertises a fully
remote option. The screening workflow verifies exceptions cited from the job
description. If the remote option's hiring area is unclear, the opening stays
in the inbox for review. Target seniority ranks the inbox, preferred employers
guide discovery, and the pay period controls how the candidate's minimum is
displayed.

Watched boards batch unseen titles against the Search Brief and cache decisions for titles on the latest complete listing. Only clearly off-target titles are filtered for new openings. Workday applies this filter before fetching details. Profile-only changes reuse grounded exclusions that depend on the posting and search preferences.

Saving search preferences updates the brief for subsequent collection. The
worker uses the latest saved profile when it checks an opening. For an
opening awaiting a decision, changes to the posting, profile, search
preferences, or policy can queue a new assessment. Switching models alone
preserves assessments and title decisions whose inputs still match. A full search can
also recheck open inbox jobs assessed automatically under an older policy,
even if discovery does not find those jobs again. The inbox labels and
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
mandatory requirement waits for the allowance to reset. Search runs shows
when deferred assessments can resume. If the main assessment uses the last
call, optional pay or eligibility evidence can remain unconfirmed. Users can
pause screening for a run while in-flight checks finish, then resume or cancel
it from Search runs. The inbox offers a cancel action when it can identify a
single run, prioritizing active collection or screening. When several runs
share that priority, users choose one in Search runs.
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
    Sources[Employer boards and careers sites] --> Worker
    Worker <--> Discovery[Discovery agent]
    Discovery <--> Search[Exa search]
    Worker <--> Graph[LangGraph assessment]
```

## Recovery and isolation

The worker claims collection and assessment independently in Postgres. Each
claim records the worker, a unique claim ID, and a 30-second lease. The worker
renews its leases every five seconds. Any worker can recover an expired claim.
Collection resumes from committed run steps. An assessment restarts from its
saved input and may repeat provider calls. The last assessment attempt starts
alone in its process. An expired lease on that attempt marks the assessment
failed and settles the run. Writes verify the claim under a row lock so a
replacement worker can resume while an expired worker unwinds.

A worker can collect in up to six workspaces at once, with one collecting run
per workspace, and screen up to four assessments concurrently. The collection
limit applies to active runs. The queue holds scheduled work when all slots
are busy. Screening
can start after its run leaves collection, including while a newer run is
collecting in that workspace. A claim batch takes one eligible assessment per
workspace before taking a second. Between batches, the longest-waiting
workspaces get the next slots. Within each workspace, first assessments precede
rechecks.

Every five seconds, maintenance reads schedule rules together and opens a
workspace transaction for each due slot. A rescreen yields between batches when
maintenance has queued a scheduled start. The same pass recovers expired work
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
