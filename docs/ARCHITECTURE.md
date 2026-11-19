# Rolewatch architecture

Rolewatch is a local-first inbox for senior applied AI and data roles. The portfolio demo uses synthetic postings and experience. A private local instance can collect public employer boards and use your own profile. The first release runs beside the existing job search.

## Design choices

| Approach | Tradeoff |
| --- | --- |
| Extend the scripts | Fastest improvement for the current search, with limited UI and orchestration examples. |
| Reuse collection in a new app | Chosen. Reuse the proven employer providers and apply the existing search lessons. Put the new workflow, state and UI in a reproducible repo. |
| Replace the search in one migration | More initial work and more risk to source coverage, prior decisions and application history. |

Next.js serves the browser UI. FastAPI owns the HTTP contract. A separate worker collects boards and evaluates queued posting versions. Postgres stores sources, versions, review actions, applications and LangGraph checkpoints. pgvector and PostgreSQL full-text search retrieve candidate experience. The local demo uses fixtures and deterministic embeddings. The optional model mode uses LangChain structured outputs and provider embeddings.

```mermaid
flowchart LR
    A[Configured employer boards] --> B[Jobmaxxing providers]
    B --> C[Stored source evidence and version comparison]
    C --> D[Postgres work queue]
    D --> E[LangGraph eligibility and fit workflow]
    F[Profile facts with full text and pgvector] --> E
    E --> G[Evidence backed outcome]
    E --> H[Review interrupt]
    H --> E
    G --> I[Inbox and application tracker]
    J[Coverage and run metrics] --- D
```

## Collection and identity

Source runs retain their successes and errors. The work queue is keyed by job identity, normalized description and facts, profile version, policy version, and evaluation mode. Material changes reopen affected decisions. An unchanged replay stores source health and creates zero new assessments. Requisition identity uses the ATS provider, board and posting ID. Same-title requisitions stay separate. A job missing from every successfully enumerated board leaves the active inbox but keeps its history. A failed fetch preserves the last known presence. Public ATS routes are allowlisted and fetched with timeouts and four concurrent board requests. Sources outside the supported ATS formats need their own adapters.

## Assessment

Deterministic code handles explicit conflicting eligibility evidence, supported compensation comparisons, deduplication and valid state transitions. Unknown Brazil or pay stays visible. Retrieval supplies relevant experience facts and every structured assessment cites literal posting evidence and existing profile fact IDs. An invalid or conflicting model result becomes a review item. An independent verification call receives the same evidence without the first judgment. Explicit fit or eligibility disagreement can pause the LangGraph via an interrupt. An accepted plausible match can display clear uncertainties. Users can decline an opening or record an application directly. Their decisions are separate from model verdicts.

The graph thread identifies an immutable assessment input. Checkpoints persist in Postgres. A database session lock gives a single worker ownership. On restart, the worker reclaims unfinished items and resumes from saved source receipts and graph checkpoints. Review requests are durable payloads and resume the same thread. A process crash may repeat an unfinished model call. Database identity constraints prevent duplicate job or application rows. Review submissions and application edits are distinct actions. The browser never receives model keys.

## Operation and evaluation

The main benchmark is a labeled synthetic corpus with strong, plausible, incidental AI, location, compensation and mandatory-language examples. The replay checks decision quality, duplicate suppression, parser evidence and restart/resume behavior. Run metrics count posting versions, source failures, model calls and provider-reported tokens. Fixture-mode token counts are zero by design and do not predict model-mode savings. Evaluate live-model precision, recall, tokens and latency against a one-pass baseline before replacing the existing search.

Demo runs keep all data on the local infrastructure. Live ATS collection contacts employer boards. Explicit model mode transmits the evidence and profile facts required for assessment to the configured provider. A public demo needs its own synthetic database and authentication before any private deployment. The first release is a single-user local app, with manual application status updates.
