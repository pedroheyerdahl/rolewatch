# 4a screening structure

## Luna replay

The 35 development and 58 challenge cases replayed against the recordings on
`main` at `6d55b0ce`. All 93 cases matched, with zero missing recordings.
The seven Luna prompt and step digests matched byte for byte.

## Paired Jev scorecard

Both arms used `ROLEWATCH_SCREENING_ENGINE=jev` and the same reply cache.
The baseline was `main` at `6d55b0ce`. These synthetic cases measure decisions,
logical provider calls, and estimated per-run cost. The shared cache precludes
a live latency comparison.

| Dataset | Cases per arm | False drops | Missed conflicts | Exclusions kept | Extra calls per posting | Cost per arm |
|---|---:|---:|---:|---:|---:|---:|
| Development | 35 | 0 → 0 | 0 → 0 | 15 | 62 → 65 (+0.09) | $0.01770 → $0.01825 |
| Challenge | 58 | 1 → 0 | 0 → 0 | 29 | 108 → 116 (+0.14) | $0.03058 → $0.03381 |

Preference confirmation rejected the unsupported on-call exclusion in
`duty-on-call-shared-twin`. Luna returned a strong match on that case.
Two pay exclusions kept their final decision through direct confirmation of
the Jev finding. The remaining baseline exclusions also held and neither dataset
gained an exclusion. The current pair includes the narrowed Jev profile payload.
Estimated live spend across the initial, refreshed, and final paired runs was
$0.0847.

## Rollout

Hosted screening stays on Luna. The new issue categories use the existing
`run_steps.category` field, so deployment needs no migration.

After merge, recapture the opt-in Jev development recording with Model regression
on `main`, using `check=record`, `target=screening`, and `engine=jev`. Commit
the artifact under `server/tests/fixtures/recordings/screening_jev/` in a follow-up.
CI skips only the superseded recording. The recaptured recording is subject
to the normal replay check.
