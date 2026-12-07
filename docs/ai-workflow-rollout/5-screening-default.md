# 5. Screening default

| | |
|---|---|
| Pull request title | Starts with `5 - ` |
| Batch | 5, alone |
| Starts after | Batch 4 is merged |
| Class | Behavior-changing: the default screening route |
| Paid runs | Both routes on the sample and a live sample, capped at \$8 |
| Needs the owner | Adjudicate the disagreements, then decide |

## Goal

Decide with fresh evidence whether Jev early exclusion becomes the default screening route, and ship that decision.

## Read first

- [Impact gate](../AI_WORKFLOWS.md#76-impact-gate) and [datasets and references](../AI_WORKFLOWS.md#74-datasets-and-references).
- `results/3a.md` and `results/4a.md`.
- [Batch 3 screening scorecards and sample recovery](results/batch-3-follow-up.md).
- "Switch screening engines" in `docs/OPERATIONS.md`.

## Before opening the sample

After Batch 4 merges, pin the exact `main` commit and record both route settings in `results/5.md`. Finish any screening changes with paired scorecards before that pin, or schedule them after Batch 5. Run Luna and Jev against that same revision. If a result suggests a code or prompt change after the sample is opened, follow the fresh-sample rule under **Leave alone**.

Use the rebuilt `data/evals/screening-sample/` in the primary checkout. Check that it is present before opening it. If running from a separate checkout at the pinned revision, copy the sample into that checkout’s ignored `data/evals/` and save the reports and cache back to the primary checkout before removing the worktree. Keep the sample and its saved inputs private. The original 3e verification datasets and hosted page-reader check are tracked in [3e](3e-verification.md) and are independent of this run.

Use the existing OpenAI, AI Gateway, and Exa evaluation credentials with the local runner. Report any missing credential before opening the sample. GitHub Model regression cannot run this private evaluation.

## Run

Run both arms on the full traffic sample from `server/`. Pass the sample's workspace UUID to both arms. Set `--out` under `data/evals/` and keep any written cache, recording, or Markdown report there as well. Identical requests reuse the same cached reply. Score quality on the tagged employer-balanced subset and economics on every comparable traffic event. Before unsealing the sample, record the confirmed screening thresholds from the impact gate. Require at least one fewer false drop per 100 quality cases, 10% lower all-in cost per traffic event, or 10% lower overall p95. Both overall and retained-posting p95 must be at most 110% of Luna.

1. **Luna arm.**

   ```sh
   python -m rolewatch.evals screening --dataset ../data/evals/screening-sample --workspace <uuid> \
     --cache ../data/evals/cache/screening-sample --max-usd 4 --out ../data/evals/5-luna.json
   ```

2. **Jev arm.**

   ```sh
   ROLEWATCH_SCREENING_ENGINE=jev python -m rolewatch.evals screening \
     --dataset ../data/evals/screening-sample --workspace <uuid> --cache ../data/evals/cache/screening-sample \
     --baseline ../data/evals/5-luna.json --max-usd 2 --out ../data/evals/5-jev.json
   ```

3. **Review file.** Write `data/evals/5-review.csv` from the quality subset. Include every visibility disagreement, a seeded tenth of visibility agreements, and every change to Recommended eligibility or a profile question. Mark why each row was selected. Adjudicate visibility, whether the evidence warrants Recommended, and whether a question would resolve a missing requirement. Use the saved posting, brief, and profile.
4. **Adjudication.** The owner fills in the review file. Rerun with the same cache and pass the verdicts via `--promotion-evidence`.
   - Copy `header.review_digest` from each arm's reviewed report into `baseline_review_digest` and `candidate_review_digest`. Set `adjudicated_quality.case_count` to the number of comparable quality-subset cases. The gate refuses evidence from a different pair of reports or denominator.
   - Count new and fixed visibility errors among visibility disagreements, with every comparable quality-subset case as the denominator. Separately count newly lost warranted recommendations and questions, including when both arms kept the opening. The reviewed rows are enriched with disagreements and are never the denominator.
   - The reviewed agreements estimate the errors both arms share. Weight the random agreement audit by its actual sampling fraction. Exclude feature-only review additions from that estimate unless randomly selected.
   - Every disagreement must have a verdict. An unreviewed disagreement makes the result inconclusive.
5. **Challenge set.** Run both arms on `tests/fixtures/screening_challenge.json`. The Jev arm may fail only cases the Luna arm already fails.
6. **Live sample.** Draw 50 events uniformly from the traffic sample for paired live runs with research. Interleave arms at equal concurrency. Record wall-clock p95 overall and on the same postings both retained. Review any newly lost recommendation or question against the evidence. Report unavailable sources and comparable counts for both paths. If coverage cannot support either p95 or parity decision, keep the result inconclusive.
7. **Volume check.** Report observed Jev early exits divided by traffic events, the fraction forwarded to Luna, and total route cost per traffic event, including structured exits, confirmations and research. Compare the employer and outcome mix with the source window.

## Decide

Promote only if **all** conditions hold:

- The challenge panel has no new failure. Net false drops rise by at most one and missed conflicts by at most three per 100 comparable quality-subset cases. No evidence-supported recommendation or warranted profile question is newly lost in the quality review or live run.
- Cost per traffic event stays within 10% of Luna. If quality worsens inside its tolerance, cost must fall by at least 30%. Both live p95 measures meet their agreed ceilings.
- At least one predeclared material gain is achieved. Passing the limits alone keeps Luna. Missing or unrepresentative evidence makes the decision inconclusive and also keeps Luna.

## Ship

- **If promoted:** make `jev` the default in `screening_engine()`, keep `ROLEWATCH_SCREENING_ENGINE=luna` as the rollback, update "Switch screening engines" in `docs/OPERATIONS.md` and the screening paragraphs of `docs/ARCHITECTURE.md`, and re-record the committed panels on the new default.
- **If kept:** change no default. Record the failing cases in `results/5.md`, and add the adjudicated disagreements to the challenge set as synthetic rewrites.
- Either way, delete the "Early-exclusion default" row from section 8 of AI workflows and state the decision in [posting screening](../AI_WORKFLOWS.md#55-posting-screening).

## Leave alone

- Cutoffs, prompts, and passage selection. If the sample shows a fixable Jev failure, stop. The fix is a new experiment against the development cases, and this block reruns afterward on a fresh sample.
- The sample itself. Adjudicated cases move to the development set after the decision and are never reused for a later promotion.

## Impact evidence

Publish both cohort sizes, the quality and feature verdicts, the challenge result, traffic cost and early-exit share, both live p95 comparisons, and which predeclared gain the candidate achieved.

## Owner actions

**Before merge**

- Fill in every disagreement in `data/evals/5-review.csv`. The result stays inconclusive while one is unreviewed.
- Decide: promote the Jev route, or keep Luna.

**After merge**

- No recording run. Each committed recording replays on the route saved with it.
- If promoted, ask for a new sample after the first week of traffic and confirm the result, as [the development cycle](../AI_WORKFLOWS.md#77-place-in-the-development-cycle) describes.

**At deploy, if promoted**

- Before the deploy, set `AI_GATEWAY_API_KEY` on the worker and `ROLEWATCH_JEV_DAILY_CALL_LIMIT` on the API and the worker. The worker refuses to start on the Jev route without the key.
- The rollback is `ROLEWATCH_SCREENING_ENGINE=luna` on the API and the worker. It re-screens nothing.
- Check Jev spend, the early-exit share, and confirmed false drops on the first searches.

## Stop and report if

- The rebuilt private sample is missing. Recover it before spending the evaluation budget or opening a new sample.
- The arms disagree on more than 40 cases. Report the pattern before asking for adjudication.
- More than a tenth of the sample is `budget_exhausted` or failed. The run is inconclusive. A budget stop or provider outage also rules out promotion below this threshold. The completed pairs remain available for diagnosis.
