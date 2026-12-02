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

The worker refreshes watched boards and verifies leads against live employer postings. Full searches also check Hacker News Jobs. With Exa and a chat model, the discovery agent uses the search brief and observed results to choose queries and leads. It can run up to eight board or web searches, look up eight Jobgether offers on employer sites, and inspect up to 32 leads. Supported boards resolve exact requisitions. For other leads, the verifier checks quoted page evidence, employer ownership, and the application link. A confirmed closure requires a quote about the exact opening.

Postings from different sources can resolve to the same opening through the ATS requisition or exact application URL. Successful board reads update presence. Failed reads and drops in search ranking preserve the last known state. For an opening awaiting a decision, changes to the posting, profile, policy, or model configuration can queue a new assessment. Application decisions have their own history.

The search brief describes the work the candidate wants. Confirmed résumé facts and manual entries supply experience evidence through full-text and vector retrieval. The model cites posting text and relevant profile facts and interprets conflicting work modes and location-specific pay terms. Code compares grounded pay with the chosen minimum. A second model check confirms a quoted pay cap before it can screen out an opening. LangGraph can look for eligibility evidence or pause for a candidate answer.

## Recovery and isolation

A Postgres advisory lock gives one worker process ownership of each database. The worker requeues abandoned work at startup and resumes collection from saved source receipts and assessment from graph checkpoints. An unfinished provider call can repeat after a crash. A saved review answer resumes the same assessment. The worker removes checkpoints in batches after the completed assessment result is stored. Synthetic runs use fixture postings and a separate demo view.

Local Compose exposes web, API, and database ports on loopback. In hosted mode, the Next.js proxy handles WorkOS sessions and same-origin writes. The API independently verifies the access token and selects a Postgres schema from the authenticated account. The worker processes each workspace within its own schema, including schedules, jobs, and checkpoints. A new account needs an approved email to provision a workspace.

## Hosted deployment

Expose the web service over HTTPS. Keep FastAPI and Postgres on the private network. Railway returns 503 when WorkOS mode is disabled.

| Services | Settings |
| --- | --- |
| Web, API, worker | `ROLEWATCH_AUTH_MODE=workos` |
| API, worker | `DATABASE_URL` pointing to the same dedicated pgvector database |
| API, worker | `ROLEWATCH_MODEL` and its provider credentials for model-powered résumé review and job assessment |
| Web | `API_ORIGIN` pointing to FastAPI, `ROLEWATCH_AUTH_CALLBACK_URL`, and a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters |
| Web, API | `WORKOS_CLIENT_ID` and `WORKOS_ISSUER` |
| API | `WORKOS_JWKS_URL` |

Register the web service's HTTPS `/auth/callback` URL in WorkOS and use it as `ROLEWATCH_AUTH_CALLBACK_URL`. Include `email` and `email_verified` in the WorkOS JWT template. [.env.example](../.env.example) points to the issuer and JWKS discovery URL.

### Schema upgrades and backfills

On the Railway API service, set **Pre-deploy Command** to
`python -m rolewatch.pilot migrate` and **Pre-deploy Timeout** to 120 seconds.
If the first deployment ran without the command, redeploy with it enabled.
Check the migration log, API health, a signed-in workspace, and the worker.
Run the same command before starting a local WorkOS API. Plain Compose
initializes its own database.

Migration 1 uses the existing `schema.sql`. Workspaces created by the old API
during that rollout are compatible. The next run records their version.
Append SQL files to `WORKSPACE_MIGRATIONS` in `store.py` and keep applied files
intact. Test with saved data and both releases creating workspaces. Deploy
readers and writers that support both schemas before removing old columns or values.

The API checks workspace versions at startup, and the worker waits for each
workspace to be ready. Starting with version 1, an older API defers new
workspace setup when it cannot provision the target schema. Existing users can
still sign in. The target commits with the first workspace upgrade, so a failure
there leaves invitations available. Later workspaces commit separately. Rerun to
resume a partial upgrade.

Run backfills over personal Railway SSH on the deployed worker. Confirm the
environment and workspace, preview the scope, and verify the result. Make runs
resumable. For releases that depend on a backfill, document when it runs and how
existing records behave until then.

### Backups and recovery

Railway uploads rotating daily PostgreSQL backups. Before changing or removing
important data, check the latest upload and use
`pg_restore --exit-on-error --no-owner --no-privileges` to restore it into a
disposable pgvector database outside production.
Verify a workspace, a known posting, and its application history. Remove the
test database and record the archive date and outcome.

Fix schema errors with a forward migration. When restoring production, account
for writes made after the backup.

### Workspaces

Run the operator commands from the server environment. To approve an email, point `DATABASE_URL` to the pilot database and run the following command.

```sh
python -m rolewatch.pilot allow person@example.com
```

To move an existing single-user workspace, restore a backup to a separate
database. Point `DATABASE_URL` to the restored copy and run the following
commands before starting the hosted instance. Use the owner's immutable
WorkOS user ID for `--subject`.

```sh
python -m rolewatch.pilot adopt-owner --expect-database restored_db --subject user_REPLACE_ME
python -m rolewatch.pilot migrate
```
