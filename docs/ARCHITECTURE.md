# Rolewatch architecture

Rolewatch uses an AI agent to find openings beyond the boards it already watches.
A separate LangGraph workflow assesses verified openings against the candidate’s
experience and search preferences.

## Collection and assessment

Full searches combine watched-board refreshes with agent-led discovery. Both
paths feed the same verification and screening workflow.

### Adaptive discovery

The [discovery agent](../server/rolewatch/discovery.py) starts from the Search
Brief, which describes the work the candidate wants. Each step sees earlier
queries, their results, and each lead’s status. The model chooses the next
queries across hiring boards and the open web, or narrows a search to an employer
site it has already found. It can also select leads to inspect and request
employer postings for Jobgether offers. The worker runs independent Exa searches
in parallel and caps each full search at 24 queries and 72 inspections.
Full searches also check Hacker News Jobs. [Discovery limits](../server/rolewatch/config.py)

Later queries can use up to four recent applications and four skips from the
workspace. Each skip represents the newest decision for a distinct reason that
can guide discovery under the current Search Brief. Undo restores the previous
decision for feedback purposes. The first discovery checkpoint saves examples
from the past 90 days for a resumed run to reuse.

Each step that sees feedback can run one query, and that query must cite a saved
decision. A full search can run up to six of these queries, with at least one
preceding Search Brief query for each. If a feedback step times out or yields no
usable query, the worker continues from the brief. The Search Brief and posting
evidence govern screening.

### Source verification

The worker confirms that a lead is an active opening before it enters screening.
It refreshes watched boards and groups exact requisitions across discovery paths
into one verification pass per board.

For custom web leads, the page reader checks the cited job text and follows observed careers links and redirects to the exact opening. The path starts at the employer homepage or a branded careers index on the same domain, including its subdomains. It can lead to a posting on another domain. A verified posting can have no confirmed application URL. Preferred-company discovery runs on full searches and scheduled board updates. It rotates through up to five companies per run and reserves up to ten company searches per workspace per UTC day. It saves one checkpoint per attempt and reuses verified careers links. Exa subpages and ATS listing pages can supply leads for exact openings. Board watches come from explicit user actions. The tracked-application refresh rechecks postings with a supported ATS URL or a previously verified ATS board origin. A confirmed closure requires HTTP absence or a quote about the exact opening.

Adapters retain provider payloads and map advertised worksites, applicant locations, workplace mode, employment and pay into source fields. The assessment considers these fields alongside the posting description. Greenhouse refreshes check exact pay details for up to five shortlisted jobs across the run and reuse the result while the listing revision matches. Interrupted reads count against the same run budget.

Postings from different sources can resolve to the same opening through the ATS requisition or exact application URL. Employer-site postings on distinct URLs also need the same publisher domain or an observed redirect from the saved posting. A complete board read can replace a missing posting with an exact repost under the same hiring terms. Ads that remain live keep their requisition IDs. The inbox groups ads with equivalent evidence and lets the user choose which posting to act on. Failed reads and drops in search ranking preserve the last known state.

### Evidence-based screening

The [LangGraph workflow](../server/rolewatch/graph.py) first checks whether
structured posting facts establish a conflict. When the posting needs
interpretation, the model assesses the actual work and requirements using the
candidate’s saved work history, education, certifications, languages, and manual
facts. It also interprets ambiguous location and pay terms. The workflow checks
that each quote appears in its source and each cited profile fact exists. Code
compares published pay with the candidate’s minimum. A pay cap inferred from
posting text needs a second model check before it can screen out an opening.

If relevant location eligibility remains unclear, the workflow can look up
more evidence about where the person can work or where the employer is based.
When an assessment calls for the candidate’s judgment, LangGraph pauses with a
question and resumes the same assessment from its checkpoint when they confirm the match.
The inbox shows separate verdicts for role, requirements, location, and pay.
Missing evidence stays marked as unclear. Recommended uses the saved assessment
to order openings before paginating them.

Watched boards batch unseen titles against the Search Brief and cache decisions for titles on the latest complete listing. Only clearly off-target titles are filtered for new openings. Workday applies this filter before fetching details. Profile-only changes reuse grounded exclusions that depend on the posting and search preferences.

Only an explicit search request or a current schedule slot starts a new run. The hosted scheduler checks slots independently of collection and gives due work priority when capacity opens. Scheduled runs must start collection within their configured local minute. A queued run that cannot start by its deadline expires in Search runs. Collection that already started can resume after interruption. Saving search preferences takes effect the next time collection checks an opening. For an opening awaiting a decision, changes to the posting, profile, search preferences, policy, or model configuration can queue a new assessment. A full search also rechecks up to 100 open, automatically assessed inbox jobs under an older policy, even if discovery does not find those jobs again. The inbox labels and keeps the previous result visible while a recheck is pending, failed, or cancelled. A screening answer applies to the current assessment. Application decisions have their own history.

Each workspace has a daily screening allowance for title triage, follow-ups, and retries. See [pilot usage](OPERATIONS.md#pilot-access-and-usage) for the cap. At the screening limit, known openings still refresh, untriaged new titles wait for the next board refresh, and Search runs shows when deferred assessments can resume. Users can pause screening for a run while in-flight checks finish, then resume or cancel it from Search runs. If the main assessment used the last call, it can finish with pay unconfirmed.

## Service boundaries

Next.js serves the inbox and forwards API requests to FastAPI. FastAPI reads jobs and records user decisions and search requests in Postgres. A separate worker collects postings, runs assessments, and saves source receipts and LangGraph checkpoints in the same database.

```mermaid
flowchart LR
    Browser --> Web[Next.js]
    Web --> API[FastAPI]
    API --> DB[(Postgres)]
    DB <--> Worker
    Sources[Employer boards and careers sites] --> Worker
    Worker <--> Discovery[Discovery agent]
    Discovery <--> Search[Exa search]
    Worker <--> Graph[LangGraph assessment]
```

## Recovery and isolation

A Postgres advisory lock gives one worker process ownership of each database. The worker requeues abandoned work at startup and resumes collection from saved source receipts and assessment from graph checkpoints. An unfinished provider call can repeat after a crash. A saved review answer resumes the same assessment. The worker removes checkpoints in batches after the completed result is stored, or when a cancelled or superseded assessment has only startup state that can be replayed from its saved input. The database test suite replays synthetic postings through the search and worker paths in a disposable database.

The same worker pass drops the input payload from cancelled and superseded assessments once they fall out of the job's current and previous versions and have no saved review or checkpoints. It preserves the assessment row and restores the input if the same version is queued again.

Assessment threads use separate savers backed by a bounded checkpoint connection pool. In hosted mode each checkout selects the current workspace schema. A fresh assessment saves a checkpoint when it exits for completion or review. An assessment that needs paid eligibility research saves the primary result before starting the follow-up. Resumed runs keep step-by-step checkpointing.

Local Compose exposes web, API, and database ports on loopback. The web container rejects résumé uploads larger than 5 MB before forwarding requests to Next.js. In hosted mode, the Next.js proxy handles WorkOS sessions and same-origin writes. The API independently verifies the access token and selects a Postgres schema from the authenticated account. The worker processes each workspace within its own schema, including schedules, jobs, and checkpoints. A new account needs an approved email by default. In capped signup mode a verified account can join while slots remain. The API and worker reserve paid calls against the same Postgres ledger. A workspace block denies new API requests and paid-call reservations.

## Hosted deployment

The web service is the public HTTPS entry point. The API, worker, and Postgres
run on Railway's private network. The API and worker share a dedicated PostgreSQL
database. Hosted web requests return 503 when WorkOS mode is disabled.

The API service owns schema upgrades through its pre-deploy command. The API
checks workspace versions at startup, and the worker waits for each workspace
to be ready. A separate service backs up Postgres daily.

See the [operations guide](OPERATIONS.md) for hosted setup and maintenance.
