# Observability

- **Browser request.** In Railway’s Log Explorer, find `proxy_completed`, then filter by `@request_id:<id>` to see the API route, status, duration, and failure reason when available.
- **Search run.** Take the `run_id` from `run_queued` and filter by `@run_id:<id>` to follow collection, discovery, screening, and provider calls.

| Filter | Shows |
| --- | --- |
| `@message:request_completed AND @status:422` | API rejections. Inspect `reason`. |
| `@message:stage_completed AND @outcome:error` | Failed operations. Inspect `stage` and the request or run ID. |
| `@message:collection_completed AND @outcome:error` | Failed board checks. |
| `@message:worker_heartbeat` | Worker activity, queue counts, and oldest queued run age in milliseconds. |
| `@message:worker_recovered` | Work requeued after restart. |

`/api/health` checks database connectivity. Use worker heartbeats for progress and Run details for outcomes, including board failures in completed runs. Keep URLs, payloads, filenames, résumé text, prompts, and exception messages out of telemetry.

## Optional Railway tracing

Enable manual tracing for the web, API, and worker services. The API and worker export spans when Railway supplies `OTEL_EXPORTER_OTLP_ENDPOINT`. The API joins sampled upstream traces. Match separate worker traces to requests by `run_id`.

## Smoke checks

1. In a disposable Compose project without provider keys, open `/api/health` through the web service and match the web and API request IDs.
2. Run the [worker restart replay](../README.md#develop-and-verify) and check worker events by run ID.
3. After enabling tracing, match a sampled API trace to its request log and a demo worker trace to its run log.
