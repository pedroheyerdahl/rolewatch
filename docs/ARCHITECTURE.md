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

Source runs retain their successes and errors. The work queue is keyed by job identity, normalized description and facts, profile version, policy version, and evaluation mode. Material changes reopen affected decisions. An unchanged replay stores source health and creates zero new assessments. Requisition identity uses the ATS provider, board and posting ID. Same-title requisitions stay separate unless a strong alias or matching listing on the same board identifies a copy. A job missing from every successfully enumerated board leaves the active inbox but keeps its history. A failed fetch preserves the last known presence. The collector calls each provider's public board API from Python. Routes are allowlisted, redirects are refused, and boards are fetched four at a time with timeouts. Sources outside the supported ATS formats need their own adapters.

An optional local tracker import carries over application history, declines, employer exclusions, and focused boards. Previously shown jobs carry only their identities for deduplication. The workbook and historical screening data stay outside the repo. The import leaves an unknown historical status date blank and preserves subsequent Rolewatch edits on repeat import.

## Assessment

The Search Brief defines work targets, exclusions, location and employer preferences, and pay. Titles and work targets guide Exa discovery. The model quotes the primary responsibility and ties it to a saved work target before assessing experience. The default targets cover data engineering and architecture, and applied AI and agent engineering.

PDF and text résumé previews extract literal work statements locally. Only confirmed statements become candidate evidence. Revising a résumé can retire old imported statements, and manual facts and corrections are preserved. Each distinct fact text is embedded once per embedding provider, when an assessment first retrieves it.

Run search combines watched boards and configured Exa discovery. Rolewatch combines host-restricted ATS searches with bounded employer-blind searches. Supported ATS links go through exact requisition verification. For other public URLs, Exa supplies fresh page text. Only verified employer postings enter screening. Open-web leads retain their URL and verification state, and previously verified openings can be rechecked even if they fall out of the search results. Successful hits share identity, the version queue, and application records with board scans. Query receipts are kept in the database. Query receipts and lead states resume independently. Discovery does not infer closure from search results. Watched boards are added through the importer, when a role on a board matches, and for the boards of jobs already applied to. The inbox shows collection and screening progress and filters results by user action.

The eligibility gate checks location, required languages and published comparable compensation. In the foreign-employer search mode it requires evidence of where the hiring employer is based and proof of hiring from the candidate’s residence. A named employer’s own posting, company site, or company profile can supply country evidence. Portuguese wording is a signal to verify the employer. Unconfirmed cases go to Screened out. After the gate, two assessments use literal posting evidence and verified profile facts. The graph defers a proposed match when verification disagrees and interrupts for a decision only when the applicant can resolve a specific question.

The graph thread identifies an immutable assessment input. Checkpoints persist in Postgres. A database session lock gives a single worker ownership, so any item still marked running at startup was abandoned and is queued again. The worker resumes from saved source receipts and graph checkpoints. A failed assessment is retried from its last checkpoint up to three times, and a later search retries one that exhausted its attempts. Review requests are durable payloads and resume the same thread. A process crash may repeat an unfinished model call. Database identity constraints prevent duplicate job or application rows. Status changes have their own timestamps, and discovering new posting text does not create a status event. The browser never receives model keys.

## Operation and evaluation

The main benchmark is a labeled synthetic corpus with strong, plausible, incidental AI, location, compensation and mandatory-language examples. The replay checks decision quality, duplicate suppression, parser evidence and restart/resume behavior. Run metrics count posting versions, matches, reviews and source failures. Each assessment stores its model calls and provider-reported tokens. Evaluate live-model precision, recall, tokens and latency against a one-pass baseline before relying on a model configuration.

Fixture runs keep synthetic data on the local infrastructure. Live ATS collection contacts employer boards. Explicit model mode transmits the evidence and profile facts required for assessment to the configured provider. Rolewatch is a single-user local app with manual application status updates.
