# Job index rollout status

The shared index replaced per-user discovery in [the idx-6 cutover](https://github.com/pedroheyerdahl/rolewatch/pull/414). The [architecture](../ARCHITECTURE.md#index-matching) describes how matching works, and the [operations guide](../OPERATIONS.md#index-matching) covers the backtest and cutover rollback.

The [idx-8 matching review](idx-8-matching-review.md) is open. It needs at least 200 distinct positives from at least five workspaces for a paired comparison of first-run recall and screening spend. The [cutover backtest](results/idx-6.md) used 193 positives from five workspaces. The review requires labels from post-cutover first runs.

Keep the [matching design](matching-design.md) and [dated results](results/) until the owner decides the screening cap and which deferred items to start. Then follow idx-8’s instructions to preserve measurements cited by standing decisions and retire this folder.
