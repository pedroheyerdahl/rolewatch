# Rolewatch architecture

Next.js serves the inbox and forwards API requests to FastAPI. FastAPI reads jobs and records user decisions and search requests in Postgres. A separate worker collects postings, runs assessments, and saves source receipts and LangGraph checkpoints in the same database.

```mermaid
flowchart LR
    Browser --> Web[Next.js]
    Web --> API[FastAPI]
    API --> DB[(Postgres)]
    DB <--> Worker
    Boards[Employer boards and verified leads] --> Worker
    Worker <--> Graph[LangGraph assessment]
```

## Collection and assessment

The worker refreshes watched boards and verifies leads against live employer postings. Full searches also check Hacker News Jobs. With Exa and a chat model, the discovery agent batches independent board and web queries, searches observed employer sites for individual openings, looks up Jobgether offers, and selects leads to inspect. The [broad discovery budget](../server/rolewatch/config.py) caps the agent at 24 queries and 72 inspections per full search. Rolewatch groups exact requisitions from all discovery paths into one verification pass per board.

The discovery agent starts from the Search Brief. Later queries can use up to four recent applications and four skips with recognized reasons from the workspace. Undo restores the previous decision for feedback purposes. The first discovery checkpoint saves examples from the past 90 days so a resumed run uses the same examples. Each step that sees feedback can run only one query, and that query needs a cited decision. A full search can run up to six of these queries, with at least one preceding Search Brief query for each. If a feedback step times out or yields no usable query, the worker continues from the brief. The Search Brief and posting evidence govern screening.

For custom web leads, the page reader checks the cited job text and follows observed careers links and redirects to the exact opening. The path starts at the employer homepage or a branded careers index on the same domain, including its subdomains. It can lead to a posting on another domain. A verified posting can have no confirmed application URL. Preferred-company discovery runs on full searches and scheduled board updates. It rotates through up to five companies per run and reserves up to ten company searches per workspace per UTC day. It saves one checkpoint per attempt and reuses verified careers links. Exa subpages and ATS listing pages can supply leads for exact openings. Board watches come from explicit user actions. The tracked-application refresh rechecks postings with a supported ATS URL or a previously verified ATS board origin. A confirmed closure requires HTTP absence or a quote about the exact opening.

Adapters retain provider payloads and map advertised worksites, applicant locations, workplace mode, employment and pay into source fields. The assessment considers these fields alongside the posting description. Greenhouse refreshes check exact pay details for up to five shortlisted jobs across the run and reuse the result while the listing revision matches. Interrupted reads count against the same run budget.

Postings from different sources can resolve to the same opening through the ATS requisition or exact application URL. Employer-site postings on distinct URLs also need the same publisher domain or an observed redirect from the saved posting. Successful board reads update presence. Failed reads and drops in search ranking preserve the last known state.

For an opening awaiting a decision, changes to the posting, profile, policy, or model configuration can queue a new assessment. A full search also rechecks up to 100 open, automatically assessed inbox jobs under an older policy, even if discovery does not find those jobs again. The inbox labels and keeps the previous result visible while a recheck is pending, failed, or cancelled. A screening answer applies to the current assessment. Application decisions have their own history.

Watched boards batch unseen titles against the Search Brief and cache decisions for titles on the latest complete listing. Only clearly off-target titles are filtered for new openings. Workday applies this filter before fetching details. Profile-only changes reuse grounded exclusions that depend on the posting and search preferences.

Each workspace can make up to 2,000 screening model calls per UTC day, including title triage, follow-ups, and retries. Shared provider limits can reduce the available calls further. At the screening limit, known openings still refresh, untriaged new titles wait for the next board refresh, and Search runs shows when deferred assessments can resume. Users can pause screening for a run while in-flight checks finish, then resume or cancel it from Search runs. If the main assessment used the last call, it can finish with pay unconfirmed.

The search brief describes the work the candidate wants. Screening uses their saved work history, education, certifications, languages, and manual facts. The model cites posting text and relevant profile facts and interprets conflicting work modes and location-specific pay terms. Code compares grounded pay with the chosen minimum. A second model check confirms a quoted pay cap before it can screen out an opening. LangGraph can look for eligibility evidence or pause for a candidate answer. The inbox shows separate verdicts for role, requirements, location, and pay. Missing evidence stays marked as unclear. Recommended uses the saved assessment to order openings before paginating them.

## Recovery and isolation

A Postgres advisory lock gives one worker process ownership of each database. The worker requeues abandoned work at startup and resumes collection from saved source receipts and assessment from graph checkpoints. An unfinished provider call can repeat after a crash. A saved review answer resumes the same assessment. The worker removes checkpoints in batches after the completed result is stored, or when a cancelled or superseded assessment has only startup state that can be replayed from its saved input. The database test suite replays synthetic postings through the search and worker paths in a disposable database.

Assessment threads use separate savers backed by a bounded checkpoint connection pool. In hosted mode each checkout selects the current workspace schema. A fresh assessment saves a checkpoint when it exits for completion or review. An assessment that needs paid eligibility research saves the primary result before starting the follow-up. Resumed runs keep step-by-step checkpointing.

Local Compose exposes web, API, and database ports on loopback. In hosted mode, the Next.js proxy handles WorkOS sessions and same-origin writes. The API independently verifies the access token and selects a Postgres schema from the authenticated account. The worker processes each workspace within its own schema, including schedules, jobs, and checkpoints. A new account needs an approved email by default. In capped signup mode a verified account can join while slots remain. The API and worker reserve paid calls against the same Postgres ledger. A workspace block denies new API requests and paid-call reservations.

## Hosted deployment

The web service is the public HTTPS entry point. The API, worker, and Postgres
run on Railway's private network. The API and worker share a dedicated PostgreSQL
database. Hosted web requests return 503 when WorkOS mode is disabled.

The API service owns schema upgrades through its pre-deploy command. The API
checks workspace versions at startup, and the worker waits for each workspace
to be ready. A separate service backs up Postgres daily.

See the [operations guide](OPERATIONS.md) for hosted setup and maintenance.
