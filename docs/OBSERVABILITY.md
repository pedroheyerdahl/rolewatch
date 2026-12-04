# Observability

- **Browser request.** In Railway’s Log Explorer, find `proxy_completed`, then filter by `@request_id:<id>` to see the API route, status, duration, and failure reason when available.
- **Search run.** Take the `run_id` from `run_queued` and filter by `@run_id:<id>` to follow collection, discovery, screening, and provider calls.

| Filter | Shows |
| --- | --- |
| `@message:request_completed AND @status:422` | API rejections. Inspect `reason`. |
| `@message:stage_completed AND @outcome:error` | Failed operations. Inspect `stage` and the request or run ID. |
| `@message:collection_completed AND @outcome:error` | Failed board checks. |
| `@message:worker_heartbeat` | Worker activity, queue counts, oldest queued run age in milliseconds, `last_successful_search_at`, and `checkpoint_threads_pruned` in the last committed batch per workspace. |
| `@message:worker_recovered` | Work requeued after restart. |

`/api/health` checks database connectivity. Use worker heartbeats for progress and Run details for outcomes. The last successful search is a full search in the `complete` state. Board refreshes and partial searches do not advance it. Keep URLs, payloads, filenames, résumé text, prompts, and exception messages out of telemetry.

## Smoke checks

1. In a disposable Compose project without provider keys, open `/api/health` through the web service and match the web and API request IDs.
2. Run the [worker restart replay](../README.md#develop-and-verify) and check worker events by run ID.
