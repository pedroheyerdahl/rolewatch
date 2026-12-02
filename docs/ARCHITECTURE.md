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

The worker refreshes watched boards and verifies leads against live employer postings. Full searches also check Hacker News Jobs. With Exa and a chat model, the discovery agent can run up to eight board or web searches, batching up to two independent queries per turn. It can also look up eight Jobgether offers on employer sites. Rolewatch groups exact requisitions from general search by board and verifies them automatically. The agent can select up to 32 other leads for inspection, including candidates it matched to Jobgether offers. For custom web leads, Rolewatch checks the claimed employer against a trusted hostname and validates the quoted page evidence and application link. A confirmed closure requires a quote about the exact opening.

Postings from different sources can resolve to the same opening through the ATS requisition or exact application URL. Successful board reads update presence. Failed reads and drops in search ranking preserve the last known state. For an opening awaiting a decision, changes to the posting, profile, policy, or model configuration can queue a new assessment. Application decisions have their own history.

The search brief describes the work the candidate wants. Screening uses their saved work history, education, certifications, languages, and manual facts. The model cites posting text and relevant profile facts and interprets conflicting work modes and location-specific pay terms. Code compares grounded pay with the chosen minimum. A second model check confirms a quoted pay cap before it can screen out an opening. LangGraph can look for eligibility evidence or pause for a candidate answer. The inbox shows separate verdicts for role, requirements, location, and pay. Missing evidence stays marked as unclear. Recommended uses the saved assessment to order openings before paginating them.

## Recovery and isolation

A Postgres advisory lock gives one worker process ownership of each database. The worker requeues abandoned work at startup and resumes collection from saved source receipts and assessment from graph checkpoints. An unfinished provider call can repeat after a crash. A saved review answer resumes the same assessment. The worker removes checkpoints in batches after the completed assessment result is stored. The local replay command uses fixture postings and a separate demo view.

Local Compose exposes web, API, and database ports on loopback. In hosted mode, the Next.js proxy handles WorkOS sessions and same-origin writes. The API independently verifies the access token and selects a Postgres schema from the authenticated account. The worker processes each workspace within its own schema, including schedules, jobs, and checkpoints. A new account needs an approved email to provision a workspace.

## Hosted deployment

The web service is the public HTTPS entry point. The API, worker, and Postgres
run on Railway's private network. The API and worker share a dedicated PostgreSQL
database. Hosted web requests return 503 when WorkOS mode is disabled.

The API service owns schema upgrades through its pre-deploy command. The API
checks workspace versions at startup, and the worker waits for each workspace
to be ready. A separate service backs up Postgres daily.

See the [operations guide](OPERATIONS.md) for hosted setup and maintenance.
