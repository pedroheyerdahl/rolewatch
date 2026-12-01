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

The worker refreshes watched boards and verifies leads against live employer postings. Full searches also check Hacker News Jobs. Exa enables Jobgether lead lookup and, with a chat model, adaptive discovery. The agent uses the search brief and observed search and verification results to choose its next queries and leads. It can run up to eight searches and inspect up to 32 leads. Supported boards resolve exact requisitions. For other leads, the verifier checks quoted page evidence, employer identity, and the application link.

Postings from different sources can resolve to the same opening through the ATS requisition or exact application URL. Successful board reads update presence. Failed reads and drops in search ranking preserve the last known state. For an opening awaiting a decision, changes to the posting, profile, policy, or model configuration can queue a new assessment. Application decisions have their own history.

The search brief describes the work the candidate wants. Confirmed résumé facts and manual entries supply experience evidence through full-text and vector retrieval. The model cites posting text and relevant profile facts. Pay below the chosen minimum and confirmed eligibility conflicts can screen a job out. LangGraph can look for employer eligibility evidence or pause for a candidate answer.

## Recovery and isolation

A Postgres advisory lock gives one worker process ownership of each database. The worker requeues abandoned work at startup and resumes collection from saved source receipts and assessment from graph checkpoints. An unfinished provider call can repeat after a crash. A saved review answer resumes the same assessment. Synthetic runs use fixture postings and a separate demo view.

Local Compose exposes web, API, and database ports on loopback. In hosted mode, the Next.js proxy handles WorkOS sessions and same-origin writes. The API independently verifies the access token and selects a Postgres schema from the authenticated account. The worker processes each workspace within its own schema, including schedules, jobs, and checkpoints. A new account needs an approved email to provision a workspace.

## Hosted deployment

Open deployable pull requests against `main`. When a stacked pull request targets a feature branch, track the change in a follow-up pull request until it merges into `main`. After merge, check that Railway reports a successful production deployment for a commit that contains the change. For screening changes, refresh the affected listings and confirm their placement in the inbox.

Expose the web service over HTTPS. Keep FastAPI and Postgres on the private network. Railway returns 503 when WorkOS mode is disabled.

| Services | Settings |
| --- | --- |
| Web, API, worker | `ROLEWATCH_AUTH_MODE=workos` |
| API, worker | `DATABASE_URL` pointing to the same dedicated pgvector database |
| Web | `API_ORIGIN` pointing to FastAPI, `ROLEWATCH_AUTH_CALLBACK_URL`, and a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters |
| Web, API | `WORKOS_CLIENT_ID` and `WORKOS_ISSUER` |
| API | `WORKOS_JWKS_URL` |

Register the web service's HTTPS `/auth/callback` URL in WorkOS and use it as `ROLEWATCH_AUTH_CALLBACK_URL`. Include `email` and `email_verified` in the WorkOS JWT template. [.env.example](../.env.example) points to the issuer and JWKS discovery URL.

Run the operator commands from the server environment. To approve an email, point `DATABASE_URL` to the pilot database and run the following command.

```sh
python -m rolewatch.pilot allow person@example.com
```

To move an existing single-user workspace, restore a backup to a separate database. Point `DATABASE_URL` to the restored copy and run the migration before starting the hosted instance. Use the owner's immutable WorkOS user ID for `--subject`.

```sh
python -m rolewatch.pilot adopt-owner --expect-database restored_db --subject user_REPLACE_ME
```
