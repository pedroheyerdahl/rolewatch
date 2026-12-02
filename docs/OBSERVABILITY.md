# Observability

The web proxy, API and worker write one-line JSON events to stdout. Railway's
Observability log explorer can filter their attributes, including across services.
Railway retains logs according to the project plan.

For a failed browser request, find `proxy_completed`, copy `request_id`, then
search `@request_id:<id>`. The matching `request_completed` event contains the
API route, status, duration and, for validation and résumé failures, a bounded
reason. A `stage_completed` event with `outcome:error` identifies the operation
that failed. `run_queued` ties an API request to `run_id`; search `@run_id:<id>`
for collection, discovery, assessment and provider events. Scheduled runs emit
`run_queued` with `outcome:scheduled`. Worker events in WorkOS mode include an
opaque workspace ID. IDs are for finding individual events, not metric labels.

### Log Explorer filters

- `@message:request_completed AND @status:422` finds rejected API requests. Inspect `reason`.
- `@message:stage_completed AND @outcome:error` finds failed operations. Inspect `stage` and `run_id` or `request_id`.
- `@message:collection_completed AND @outcome:error` finds failed board collections.
- `@message:worker_heartbeat` shows worker activity, queue counts, and the oldest queued run age in milliseconds. Compare missing heartbeats with the service deployment and expected workspace activity.
- `@message:worker_recovered` shows work returned to the queue after a restart.

The API health endpoint checks API-to-database connectivity. Worker heartbeats
show progress separately. Run details and persisted source receipts record outcomes
for individual runs. Collection failures can coexist with a completed run.
Logs omit request bodies, prompts, résumé text, filenames, provider payloads,
and exception messages. Some existing database receipts contain source-specific
error details.

To smoke-test locally, start a disposable Compose project without provider keys,
request `/api/health` through the web service, and check that the web and API
logs contain the same `request_id`. Start a demo run and check the worker logs
for `run_claimed`, collection and assessment events. Restart the worker and run
`scripts/replay.py --restart-worker` against the disposable project to check
recovery. Never use production data for this test.

Railway provides resource metrics alongside these searchable events.

## Optional Railway tracing

After deployment, enable tracing in Railway for the web, API and worker services.
Use **manual instrumentation** so route and stage attributes stay bounded.
Railway supplies `OTEL_EXPORTER_OTLP_ENDPOINT` and the other OTLP settings to
those services. The Python process exports manually scoped spans when that
endpoint is present and uses no-op spans when it is absent. Logs work either way.
The proxy forwards W3C trace context to the API. If the incoming request has
a sampled upstream trace, the API span joins it. Worker runs and assessments
create independent traces. Use `run_id` in the logs to connect them to requests.
Span attributes contain opaque IDs, status codes and bounded failure categories.
they exclude request content, URLs, provider payloads and exception messages.

To verify after enabling, make a test request and open the API trace in Railway;
check its request ID against the matching log and inspect its child stages. Run a
demo search and inspect a worker trace alongside its run ID in logs. A missing
trace may mean the request was unsampled or tracing was not enabled for that
service. Railway's tracing availability and retention depend on its current
settings and plan. No production tracing setting is changed by this repository.
