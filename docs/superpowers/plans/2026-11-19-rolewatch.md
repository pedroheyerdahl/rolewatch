# Rolewatch Implementation Plan

> Implement in independent slices. Verify each slice before combining them.

**Goal** — Ship a local full-stack job inbox with real durable agent review and a reproducible portfolio demo.

**Architecture** — Collect the public Ashby, Greenhouse and Lever board APIs. Use an immutable versioned queue, Postgres checkpoints, and an evidence-first API that serves a Next.js UI.

**Stack** — Python 3.12, FastAPI, LangChain, LangGraph, Postgres with pgvector, Next.js and Docker Compose.

**Spec** — [Architecture](../../ARCHITECTURE.md).

## Constraints

- Use synthetic data for the demo. Keep this repo independent of the active personal tracker and private search ledger.
- Persist source failures and resume graph interrupts. Preserve user status edits and suppress declined opportunities from the inbox.
- Validate source URLs, model output, evidence quotes and profile references.
- Provide a one-command Compose setup and a key-free demo scenario.

## Tasks

- [x] Collector and corpus. Implement `rolewatch.collector.collect(source)` for a public ATS board. Normalize opening text, location, compensation and source URLs. Add synthetic fixture postings, profile facts and labels. Check same-title identities, unknown metadata, cross-provider parser behavior and malformed results.
- [x] Data and workflow. Add database schema, hybrid retrieval, source coverage, version queue and review interruptions. Check replay, interrupted review across restart, stale-version review rejection and persistent application edits.
- [x] Browser interface. Implement Inbox, Applications, Coverage and Profile. Expose evidence, uncertainty, application status changes and review actions.
- [x] Runtime and replay. Wire Compose, lock dependencies, document setup and optional live/model mode, verify a fresh Compose build and exercise the demo end to end. Record benchmark scope in the README.

## Verification

- Backend regression suite passed 14 tests and 11 subtests. The Next.js production build and four-service Compose startup passed.
- A fresh local replay matched nine fixture outcomes. The worker restarted with a review paused, rejected a stale review submission, and then resumed the current version. The second run queued zero assessments and retained the Submitted status.
- Live, key-free scans fetched CaptivateIQ (20), Sourcegraph (8) and Fireworks AI (104). The second scan of the same 132 postings queued zero new assessments. These were collection checks without model calls.
- Chrome confirmed the inbox, the paused assessment, literal evidence, second-reader details and the review controls.
- The optional model comparison is runnable with provider credentials. No paid benchmark ran during setup.
