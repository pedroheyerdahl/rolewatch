# Rolewatch Multi-User Pilot Implementation Plan

> **For agentic workers:** Use inline execution. Verify each boundary before enabling invited accounts.

**Goal:** Let invited users sign in on mobile and safely use their own Rolewatch workspace.

**Architecture:** WorkOS AuthKit verifies identity. Rolewatch maps the immutable WorkOS user ID to a personal workspace. The pilot uses one Postgres database with a schema per workspace and a separate schema for the vector extension. Tenant queries never search the legacy `public` schema. The existing application and worker SQL can run in the selected workspace. Sharing a public posting catalog is future work.

**Tech stack:** Next.js, FastAPI, psycopg, Postgres and pgvector, WorkOS AuthKit.

**Spec:** The invite-only Google sign-in, empty workspace for new users, and two-account isolation checks agreed in chat.

## Steps

- [x] Implement workspace provisioning and connection scoping in `server/rolewatch/store.py`. Test concurrent provisioning, same job ID with distinct outcomes, access to an unrelated job, profile and schedule separation, and compatibility with the existing SQL.
- [ ] Wire the verified AuthKit subject through the Next.js proxy to a FastAPI request boundary that fails closed. Invitees receive a scoped session only after provisioning. Test direct requests without credentials and sessions from two accounts, including sign-out and expiry.
- [ ] Route scheduled and queued work and LangGraph checkpoints by workspace. Carry the workspace into assessment threads and cap worker concurrency. Test simultaneous work with different profiles, one poisoned queue, and tenant-specific checkpoints.
- [ ] Copy the owner's current data to their registered workspace in an isolated staging database. Verify existing search settings and record counts, validate invite and return sign-in on mobile, and rerun cross-account API and worker tests. Review the production cutover separately.

## Review focus

- Unprovisioned or stale identities fail closed. Postgres must never fall back to legacy data or another workspace because a relation or schema is missing.
- Provisioning can be retried and may run concurrently. A successful registry mapping and initialized schema should commit together.
- New workspaces start with empty private data and a disabled search schedule. They may use the starter source definitions.
- The pilot schema layout duplicates collected postings for now. This keeps existing collection and screening behavior while the number of invited accounts is small.

## Verification

- Six integration tests verify profile, schedule, job status, application events, checkpoint isolation, provisioning, and context propagation in assessment threads. The full backend suite passed with 179 tests and 25 subtests.
- Each configured worker batch carries the selected workspace into assessment threads. The scheduler still needs workspace dispatch and ownership before enabling the pilot.
