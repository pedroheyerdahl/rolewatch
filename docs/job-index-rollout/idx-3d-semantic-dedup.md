# idx-3d. Semantic dedup

| | |
|---|---|
| Pull request title | Starts with `idx-3d - ` |
| Batch | idx-3, prompted with idx-3a to idx-3c. |
| Starts after | idx-2 is merged |
| Class | Behavior-changing for the index |
| Paid runs | Labeling and paired runs, capped at \$5 |
| Needs the owner | Merge, and confirming about 60 pair labels |

## Goal

Merge postings that are the same opening but share no requisition ID or apply URL: one employer on two ATSs, a feed item and its employer posting, a repost with a new ID. Exact identity keys already catch most repeats. Research finds no single text method is enough for the rest, so the step layers cheap checks and asks a model only about close pairs. [Engelbach et al.](https://arxiv.org/abs/2406.06257)

## Read first

- `identity_keys`, `matching_repost`, and `resolve_job_identity` in `server/rolewatch/store.py`.
- How the inbox groups postings with equivalent evidence, in [source verification](../ARCHITECTURE.md#source-verification).
- `index_store.py` from idx-1 and the embeddings from idx-3a if merged. This prompt computes its own text similarity and does not depend on idx-3a.

## Build

1. **Candidate pairs.** For each new opening, find open openings with the same normalized employer and a matching normalized title, and with a compatible location. Name the normalizers and the candidate limit.
2. **Similarity.** Score each pair with character-level similarity of title and description. Pairs with identical normalized title, place, and description merge, pairs below `DEDUP_DIFFERENT` stay separate, and pairs in between go to the model.
3. **Model check.** A step named `index_dedup` with a typed input (two postings' title, employer, location, and a named number of description characters) and a typed output (same opening, different opening, unclear). Unclear stays separate.
4. **Merge.** A merge links the newer opening's postings to the older opening and records the evidence. Merges are reversible through `index_store.py`.
5. **Eval target `index_dedup`.** A committed synthetic panel of about 40 pairs and a private set built from the index, labeled by the owner. Primary error: two different openings merged. Secondary error: a duplicate left separate.

## Leave alone

- Workspace `duplicate_of` and inbox grouping. Workspaces see merged openings through their identity keys.

## Done when

- Unit tests cover each band and a reversed merge.
- The `index_dedup` panel replays in CI.
- The unit and database suites pass.

## Impact evidence

The `index_dedup` scorecard on the labeled set, the share of new openings merged per crawl, and model calls per crawl with cost.

## Owner actions

**Before merge**

- Confirm or correct about 60 pair labels the agent proposes.
- Give the agent an OpenAI evaluation key.

**After merge**

- Run Model regression on `main` with `check=record` and `target=index_dedup`, and commit the recording under `server/tests/fixtures/recordings/index_dedup/` unless it was recorded locally.

**At deploy**

- Deploy outside the crawls (05:00 and 17:00 UTC, 02:00 and 14:00 in São Paulo, while a crawl runs): the migration drops `opening_sources`, which a crawl still running on the old worker reads, so that crawl would fail and its unread sources would wait for the next slot.
- There is no runtime switch. To stop merges, deploy a change that makes `index_dedup.dedup_new_openings` return without checking (the schema stays as it is), then reverse the merges already made with `index_store.unmerge_opening`.

## Stop and report if

- Different openings are merged in more than 1 of 100 labeled pairs at every threshold tried.
