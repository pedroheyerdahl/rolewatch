# 5. Screening default

| | |
|---|---|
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
- "Switch screening engines" in `docs/OPERATIONS.md`.

## Run

All commands run from `server/`. Both arms share one cache, so a posting Jev retains gets the identical Luna reply in both arms, and only Jev's exclusions can differ.

1. **Luna arm.**

   ```sh
   python -m rolewatch.evals screening --dataset ../data/evals/screening-sample \
     --cache ../data/evals/cache/screening-sample --max-usd 4 --out ../data/evals/5-luna.json
   ```

2. **Jev arm.**

   ```sh
   ROLEWATCH_SCREENING_ENGINE=jev python -m rolewatch.evals screening \
     --dataset ../data/evals/screening-sample --cache ../data/evals/cache/screening-sample \
     --baseline ../data/evals/5-luna.json --max-usd 2 --out ../data/evals/5-jev.json
   ```

3. **Review file.** Write `data/evals/5-review.csv` with every case whose visibility differs between the arms and a seeded random tenth of the cases where they agree. Each row has the posting URL, both results with their cited passages, and empty columns for the owner's verdict: visible or excluded, the deciding criterion, and the passage.
4. **Adjudication.** The owner fills in the review file. Rerun the scoring with those verdicts.
   - Errors the candidate introduces or fixes can only be among the disagreements, since a case where both arms agree is the same under either route. Count them there, and take their rate over every comparable case in the sample. The reviewed rows are enriched with disagreements and are never the denominator.
   - The reviewed agreements estimate the errors both arms share. Multiply their count by ten for the absolute rate, and report it separately from the paired change.
   - Every disagreement must have a verdict. An unreviewed disagreement makes the result inconclusive.
5. **Challenge set.** Run both arms on `tests/fixtures/screening_challenge.json`. The Jev arm may fail only cases the Luna arm already fails.
6. **Live sample.** Run both arms live, with research, on 50 postings from the sample that are still open. Report Recommended and profile-question parity and latency by path.
7. **Volume check.** From the database, report the share of first assessments in the last 30 days that ended excluded. That share is the traffic an early exit can save.

## Decide

Apply the gate to the adjudicated sample:

- **Promote** when no challenge case newly fails, false drops rise by at most one per 100 comparable cases, missed conflicts rise by at most three per 100, and all-in cost per posting does not rise by more than 10%. A rise is the errors the candidate introduces minus the ones it fixes. A result that is worse inside those tolerances also needs a cost drop of at least 30%.
- **Keep Luna** otherwise.

## Ship

- **If promoted:** make `jev` the default in `screening_engine()`, keep `ROLEWATCH_SCREENING_ENGINE=luna` as the rollback, update "Switch screening engines" in `docs/OPERATIONS.md` and the screening paragraphs of `docs/ARCHITECTURE.md`, and re-record the committed panels on the new default.
- **If kept:** change no default. Record the failing cases in `results/5.md`, and add the adjudicated disagreements to the challenge set as synthetic rewrites.
- Either way, delete the "Early-exclusion default" row from section 8 of AI workflows and state the decision in [posting screening](../AI_WORKFLOWS.md#55-posting-screening).

## Leave alone

- Cutoffs, prompts, and passage selection. If the sample shows a fixable Jev failure, stop. The fix is a new experiment against the development cases, and this block reruns afterward on a fresh sample.
- The sample itself. Adjudicated cases move to the development set after the decision and are never reused for a later promotion.

## Impact evidence

The paired scorecard with the full sample as its denominator, the shared-error estimate from the reviewed agreements, the challenge result, the live sample, the excluded share of recent traffic, and the number of adjudicated rows.

## Stop and report if

- The arms disagree on more than 40 cases. Report the pattern before asking for adjudication.
- More than a tenth of the sample is `budget_exhausted` or failed. The run is inconclusive.
