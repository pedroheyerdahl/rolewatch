# Rolewatch architecture

Rolewatch is a local-first inbox for senior applied AI and data roles. The app collects public employer boards and uses your own profile. The fixture replay uses synthetic postings and experience.

## Components

Next.js serves Jobs, Search Criteria, and Profile through a shared workspace. The Jobs page uses server filters for screened matches, unresolved assessments, and application history. FastAPI owns the HTTP contract. A separate worker collects boards and evaluates queued posting versions. Postgres stores sources, versions, review actions, applications and LangGraph checkpoints. pgvector and PostgreSQL full-text search retrieve candidate experience. Fixture runs use synthetic postings, isolated application history, and deterministic embeddings. The optional model mode uses LangChain structured outputs and provider embeddings.

```mermaid
flowchart LR
    S[Run search] --> A[Watched employer boards]
    S --> X[Optional Exa discovery]
    A --> B[Ashby, Greenhouse, Lever and Workable board APIs]
    X --> B
    B --> C[Stored source evidence and version comparison]
    C --> D[Postgres work queue]
    D --> E[LangGraph eligibility and fit workflow]
    F[Profile facts with full text and pgvector] --> E
    K[Search criteria] --> X
    K --> E
    E --> G[Evidence backed outcome]
    E --> H[Review interrupt]
    H --> E
    G --> I[Jobs]
    J[Run progress and backend diagnostics] --- D
```

## Collection and identity

Source runs retain their successes and errors. The work queue is keyed by job identity, normalized description and facts, profile version, policy version, and evaluation mode. Material changes reopen affected decisions. An unchanged replay stores source health and creates zero new assessments. Requisition identity uses the ATS provider, board and posting ID. Same-title requisitions stay separate. A job missing from every successfully enumerated board leaves the active inbox but keeps its history. A failed fetch preserves the last known presence. The collector calls each provider's public board API from Python. Routes are allowlisted, redirects are refused, and boards are fetched four at a time with timeouts. Sources outside the supported ATS formats need their own adapters.

An optional local tracker import carries over application history, declines, employer exclusions, and focused boards. Previously shown jobs carry only their identities for deduplication. The workbook and historical screening data stay outside the repo. The import leaves an unknown historical status date blank and preserves subsequent Rolewatch edits on repeat import.

## Assessment

Search criteria and experience are edited separately. Search and screening use the same brief. Titles guide discovery and seniority. The quoted primary responsibility determines whether the actual work matches. Saved criteria and relevant posting evidence are part of each assessment's version.

PDF and text résumé previews extract literal work statements locally. Only confirmed statements become candidate evidence. Revising a résumé can retire old imported statements, and manual facts and corrections are preserved. Each distinct fact text is embedded once per embedding provider, when an assessment first retrieves it.

Run search refreshes watched boards and runs an adaptive discovery agent. The agent chooses a search scope and query, sees new and known leads, and decides which leads to inspect and how to search next. The worker caps searches and inspections and persists decisions in run receipts. Supported boards verify exact requisitions. For other leads, the model reads a fresh page and the worker checks the cited role, employer domain and application evidence. Every verified posting uses the same identity and screening pipeline. Results dropping out of search never close an opening.

The worker applies directly comparable compensation and explicit structured work-mode constraints. The model judges primary work, applicant fit, remote eligibility and employer origin using supplied evidence. It must cite exact posting text and verified profile facts for a match. For an otherwise suitable job with missing eligibility evidence, LangGraph routes a bounded employer search and checks the resulting citations. Otherwise suitable jobs stay in the inbox with a caveat when remote scope or employer origin cannot be confirmed. Confirmed conflicts screen the job out. A stated monthly or annual USD salary can be compared to the minimum when the posting provides a comparable range or maximum for the candidate’s location. The fit decision remains in effect when compensation is undisclosed or ambiguous. A candidate-only question can pause the graph for human review. Application decisions remain separate from model verdicts.

The graph thread identifies an immutable assessment input. Checkpoints persist in Postgres. A database session lock gives a single worker ownership, so any item still marked running at startup was abandoned and is queued again. The worker resumes from saved source receipts and graph checkpoints. A failed assessment is retried from its last checkpoint up to three times, and a later search retries one that exhausted its attempts. Review requests are durable payloads and resume the same thread. A process crash may repeat an unfinished model call. Database identity constraints prevent duplicate job or application rows. Status changes have their own timestamps, and discovering new posting text does not create a status event. The browser never receives model keys.

## Operation and evaluation

The main benchmark is a labeled synthetic corpus with strong, plausible, incidental AI, location, compensation and mandatory-language examples. The replay checks decision quality, duplicate suppression, parser evidence and restart/resume behavior. Run metrics count posting versions, matches, reviews and source failures. Each assessment stores its model calls and provider-reported tokens. Replay labeled application decisions to measure retention and unwanted admissions. Compare discovery separately under equal search and verification budgets, using fresh verified matches as the outcome.

Fixture runs keep synthetic data on the local infrastructure. Live ATS collection contacts employer boards. Explicit model mode transmits the evidence and profile facts required for assessment to the configured provider. Rolewatch is a single-user local app with manual application status updates.
