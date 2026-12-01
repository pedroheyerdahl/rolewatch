# Rolewatch Multi-User Pilot Implementation Plan

> **For agentic workers:** Use inline execution. Verify each boundary before enabling invited accounts.

**Goal:** Let invited users sign in on mobile and safely use their own Rolewatch workspace.

**Architecture:** WorkOS AuthKit verifies identity. Rolewatch maps the immutable WorkOS user ID to a personal workspace. The pilot uses one Postgres database with a schema per workspace and a separate schema for the vector extension. Tenant queries never search the legacy `public` schema. The existing application and worker SQL can run in the selected workspace. Sharing a public posting catalog is future work.

**Tech stack:** Next.js, FastAPI, psycopg, Postgres and pgvector, WorkOS AuthKit.

**Spec:** The invite-only Google sign-in, empty workspace for new users, and two-account isolation checks agreed in chat.

## Steps

- [x] Implement workspace provisioning and connection scoping in `server/rolewatch/store.py`. Test concurrent provisioning, same job ID with distinct outcomes, access to an unrelated job, profile and schedule separation, and compatibility with the existing SQL.
- [x] Wire the verified AuthKit subject through the Next.js proxy to a FastAPI request boundary that fails closed. Invitees receive a scoped session only after provisioning. Test direct requests without credentials and sessions from two accounts, including sign-out and expiry.
- [x] Route scheduled and queued work and LangGraph checkpoints by workspace. Allow two workspaces to progress concurrently and share a pool capped at four assessments. Test different profiles, recovery from a bad queue, tenant-specific checkpoints, and progress while another search is blocked.
- [x] Rehearse the owner migration on a disposable copy of the Mac rollback database and verify the profile, schedule, records, and empty invitee workspace.
- [x] Configure WorkOS staging and verify that an invited Google account signs in and can access its restored owner workspace.
- [ ] Verify return sign-in and sign-out on mobile against the real provider before the production cutover is complete.

## Review focus

- Unprovisioned or stale identities fail closed. Postgres must never fall back to legacy data or another workspace because a relation or schema is missing.
- Provisioning can be retried and may run concurrently. A successful registry mapping and initialized schema should commit together.
- New workspaces start with empty private data and a disabled search schedule. They may use the starter source definitions.
- The pilot schema layout duplicates collected postings for now. This keeps existing collection and screening behavior while the number of invited accounts is small.

## WorkOS staging setup

Use a dedicated AuthKit staging environment and a separate Rolewatch database. Enable Google and turn off public signup in WorkOS. Configure the application’s redirect URI as `<origin>/auth/callback`, the initiate login URI as `<origin>/auth/start`, and the sign-out URI as `<origin>/sign-in`. Use the same HTTPS origin for deployment. A loopback origin is supported for local development.

Set `ROLEWATCH_AUTH_MODE=workos` on the web, API, and worker. Set `ROLEWATCH_AUTH_CALLBACK_URL`, `WORKOS_CLIENT_ID`, and a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters on the web service. Store a `WORKOS_API_KEY` there if using a confidential client. Keep the API private and set `API_ORIGIN` to its private address. Retrieve the AuthKit session metadata at `https://api.workos.com/user_management/<clientId>/.well-known/openid-configuration`. With the default WorkOS issuer mode, use `issuer` for `WORKOS_ISSUER` on the API and web and `jwks_uri` for `WORKOS_JWKS_URL` on the API.

Configure this JWT template for the staging environment. Rolewatch validates the audience and requires verified email only when creating a workspace for an invited account.

```text
{
  "aud": "rolewatch-api",
  "email": {{ user.email }},
  "email_verified": {{ user.email_verified }}
}
```

Approve each test email in Rolewatch before sending its WorkOS invitation. With `DATABASE_URL` pointing at the staging database, run the command from the repository. Email approval changes the local database only. Send invitations separately from the WorkOS dashboard after recipient approval.

```sh
uv run --locked --directory server python -m rolewatch.pilot allow tester@example.com
```

To rehearse owner adoption, restore a backup to a dedicated database with the legacy API and worker stopped. Set `DATABASE_URL` to that copy and supply the old effective `ROLEWATCH_SEARCH_TIMES` setting if the schedule was configured through the environment. Use the owner’s immutable WorkOS user ID as the subject. The command requires an exact database name and atomically moves the restored tables to the owner's workspace.

```sh
uv run --locked --directory server python -m rolewatch.pilot adopt-owner \
  --expect-database rolewatch_pilot_restore --subject user_REPLACE_ME
```

A separate local Compose project can start with a fresh database and distinct ports. Keep provider keys and the cookie password in a private environment file outside Git. To provision invites in that Compose project, run `docker compose exec -T api python -m rolewatch.pilot allow tester@example.com` with the same project selection and environment file.

## Railway production release

Railway's web, API, and worker services are deployed through the CLI. A GitHub merge leaves the existing Railway release active. Release the exact merged commit after the production identity and database are ready.

1. Configure WorkOS Production for the Railway HTTPS origin using the redirects and JWT template above. Keep public signup disabled. Set up the production Google OAuth client and confirm the owner's verified user ID in WorkOS Production. Use an empty pilot database for an initial sign-in if needed. Production has its own user IDs and signing configuration.
2. Record the live service deployments, database target, and effective schedule for rollback. Pause the legacy web and worker writes, take a fresh private backup, and restore it to a separate database. Run `adopt-owner` against that restored database with the production owner ID. Compare the full table contents, sequence states, schedule, and queue totals before switching services.
3. Deploy from a clean checkout of the merged revision. Use `web` as the build root for `web` and `server` for both `api` and `worker`. Tag each Railway deployment with the merged Git SHA. Stage the production environment variables, then point the API, worker, and backup services at the verified copy. Keep the API and database private and verify the backup job against the new database.
4. Verify deployment health and test Google sign-in and sign-out from the Railway HTTPS URL. Check the owner's searches, applications, skips, and settings from that session, and confirm that an uninvited user is denied access. If verification fails before the pilot accepts writes, restore the prior service deployments and database targets. If the pilot has accepted writes, preserve those changes before switching databases again.

## Verification

- Tested signed API tokens, rejection of uninvited or invalid sessions, workspace ownership, provisioning under concurrency, and isolated LangGraph checkpoints.
- Tested the hosted AuthKit SDK callback and sign-out with a synthetic identity provider in two separate mobile Chromium sessions. One user’s profile update was invisible to the other. A third, uninvited user was denied. A real WorkOS staging invitation also authenticated through Google and opened the restored owner workspace.
- Rehearsed the migration from the Mac rollback volume and the latest available private Railway backup. The Railway rehearsal matched all 19 tables and two sequences, with the same visible application and skip totals, profile, criteria, schedule, and recent search history as the live app. New invitees start with an empty workspace and no scheduled searches.
- The backend suite passed 185 tests and 25 subtests against a fresh pgvector database. The pilot browser checks, the legacy application and password-gate browser checks, and the production web build passed.
