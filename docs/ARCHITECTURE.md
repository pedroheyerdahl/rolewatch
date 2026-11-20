# Rolewatch architecture

Rolewatch is a local-first inbox for senior applied AI and data roles. The app collects public employer boards and uses your own profile. The fixture replay uses synthetic postings and experience.

## Design choices

| Approach | Tradeoff |
| --- | --- |
| Extend the scripts | Fastest improvement for the current search, with limited UI and orchestration examples. |
| Reuse collection in a new app | Chosen. Reuse the proven employer providers and apply the existing search lessons. Put the new workflow, state and UI in a reproducible repo. |
| Replace the search in one migration | More initial work and more risk to source coverage, prior decisions and application history. |

Next.js serves Jobs, Search Criteria, and Profile through a shared workspace. The Jobs page uses server filters for screened matches, unresolved assessments, and application history. FastAPI owns the HTTP contract. A separate worker collects boards and evaluates queued posting versions. Postgres stores sources, versions, review actions, applications and LangGraph checkpoints. pgvector and PostgreSQL full-text search retrieve candidate experience. Fixture runs use synthetic postings, isolated application history, and deterministic embeddings. The optional model mode uses LangChain structured outputs and provider embeddings.

```mermaid
flowchart LR
    S[Run search] --> A[Watched employer boards]
    S --> X[Optional Exa discovery]
    A --> B[Jobmaxxing providers]
    X --> B
    B --> C[Stored source evidence and version comparison]
    C --> D[Postgres work queue]
    D --> E[LangGraph eligibility and fit workflow]
    F[Profile facts with full text and pgvector] --> E
    E --> G[Evidence backed outcome]
    E --> H[Review interrupt]
    H --> E
    G --> I[Jobs]
    J[Run progress and backend diagnostics] --- D
```

## Collection and identity

Source runs retain their successes and errors. The work queue is keyed by job identity, normalized description and facts, profile version, policy version, and evaluation mode. Material changes reopen affected decisions. An unchanged replay stores source health and creates zero new assessments. Requisition identity uses the ATS provider, board and posting ID. Same-title requisitions stay separate. A job missing from every successfully enumerated board leaves the active inbox but keeps its history. A failed fetch preserves the last known presence. Public ATS routes are allowlisted and fetched with timeouts and four concurrent board requests. Sources outside the supported ATS formats need their own adapters.

An optional local tracker import carries over application history, declines, employer exclusions, and focused boards. Previously shown jobs carry only their identities for deduplication. The workbook and historical screening data stay outside the repo. The import leaves an unknown historical status date blank and preserves subsequent Rolewatch edits on repeat import.

## Assessment

Search preferences and experience are edited separately. Target titles and responsibilities inform Exa's bounded query plan and the model's fit assessment. Salary reference and preferred pay apply to assessment. PDF and text résumé previews extract literal work statements locally. Only confirmed statements become candidate evidence. Revising a résumé can retire old imported statements, and manual facts and corrections are preserved. The local index is built on save. Model-mode workers cache configured provider vectors by exact text and model when first using them. Search preference changes do not cause experience re-embedding.

Run search combines watched boards and configured Exa discovery. Exa searches a bounded set of public queries, deduplicates URLs, and verifies exact requisition IDs through the ATS collector. Successful hits share identity, the version queue, and application records with board scans. Unverified custom URLs and query receipts remain available through the backend. Query receipts and lead states resume independently. Discovery does not infer closure from search results. Source configuration is managed through the importer. The inbox shows collection and screening progress and filters results by user action.

Deterministic code handles explicit conflicting eligibility evidence, supported compensation comparisons, deduplication and valid state transitions. Unknown Brazil or pay stays visible. Retrieval supplies relevant experience facts and every structured assessment cites literal posting evidence and existing profile fact IDs. An invalid or conflicting model result becomes a review item. An independent verification call receives the same evidence without the first judgment. Explicit fit or eligibility disagreement can pause the LangGraph via an interrupt. An accepted plausible match can display clear uncertainties. Users can decline an opening or record an application directly. Their decisions are separate from model verdicts.

The graph thread identifies an immutable assessment input. Checkpoints persist in Postgres. A database session lock gives a single worker ownership. On restart, the worker reclaims unfinished items and resumes from saved source receipts and graph checkpoints. Review requests are durable payloads and resume the same thread. A process crash may repeat an unfinished model call. Database identity constraints prevent duplicate job or application rows. Status changes have their own timestamps. Editing a follow-up date or discovering new posting text does not create a status event. The browser never receives model keys.

## Operation and evaluation

The main benchmark is a labeled synthetic corpus with strong, plausible, incidental AI, location, compensation and mandatory-language examples. The replay checks decision quality, duplicate suppression, parser evidence and restart/resume behavior. Run metrics count posting versions, source failures, model calls and provider-reported tokens. Fixture-mode token counts are zero by design and do not predict model-mode savings. Evaluate live-model precision, recall, tokens and latency against a one-pass baseline before replacing the existing search.

Fixture runs keep synthetic data on the local infrastructure. Live ATS collection contacts employer boards. Explicit model mode transmits the evidence and profile facts required for assessment to the configured provider. Rolewatch is a single-user local app with manual application status updates.
