# Observability

- **Browser request.** In Railway’s Log Explorer, find `proxy_completed`, then filter by `@request_id:<id>` to see the API route, status, duration, and failure reason when available.
- **Search run.** Take the `run_id` from `run_queued` and filter by `@run_id:<id>` to follow matching, screening, and provider calls.

| Filter | Shows |
| --- | --- |
| `@message:request_completed AND @status:422` | API rejections. Inspect `reason`. |
| `@message:stage_completed AND @outcome:error` | Failed operations. Inspect `stage` and the request or run ID. |
| `@message:watched_refresh_incomplete` | A workspace search matched saved openings after a watched board read failed or remained paused. |
| `@message:worker_heartbeat` | Worker activity, queue counts, oldest queued run age in milliseconds, `last_successful_search_at`, and `assessment_inputs_retired` in the last committed batch per workspace. |
| `@message:worker_recovered` | Work requeued because the worker that claimed it is gone (its owner lock is free). Collection resumes from saved steps and assessments restart from saved input. |
| `@message:scheduled_run_delayed` | A refresh search started collection at least one minute after its index refresh finished, whether the worker queued it late or it waited behind other work. `queue_age_ms` reports the wait from the refresh. Use worker heartbeats to see work still waiting. |
| `@message:openai_input_usage` | Hosted OpenAI input and reported cache reads and writes. Divide the sum of `cache_read_tokens` by the sum of `input_tokens` for the same period to measure the input-token cache hit rate. |

`openai_input_usage` events and `stage_completed` events for `model_call` and `exa_request` carry `step`. Filter by `@step:<name>` to isolate a workflow step.

## Automatic stops

Every automatic stop is saved once per UTC day in `rolewatch_control.stops` and emailed to the admin (`ROLEWATCH_ADMIN_SUBJECT`). A stop is a budget or daily call limit reached, a provider billing refusal, a crash or give-up event listed in `stops.STOPS`, or a watchdog check that finds expected work missing: an overdue email, no full boards crawl in 26 hours, a Workday site outside the daily file with no complete read for 36 hours, a crawl left openings unread with no reads for a day, or no source discovery by 06:00 UTC, or an active account still without a search an hour after the latest index refresh (`refresh_not_matched`), an index step that spent over twice its usual day (`spend_spike`), or a backlog allowance left set after its last day (`inference_backlog_ended`). A stop of Rolewatch-wide work, such as a billing refusal, a failed index job, or the daily inference ceiling, is emailed within a minute. The 08:00 São Paulo summary groups nonurgent stops, including account limits, rate limits and worksite labels no reader could place. To make a new automatic stop visible, log it as an event and add its name to `stops.STOPS`.

`/api/health` checks database connectivity. Use worker heartbeats for progress and Run details for outcomes. Heartbeat entries are recorded per workspace about every 30 seconds. The last successful search is a full search in the `complete` state. Board refreshes and partial searches do not advance it. Keep URLs, payloads, filenames, résumé text, prompts, and exception messages out of telemetry.

OpenAI requests use a cache key derived from the system prompt, so an edited prompt gets a fresh key. Compare `cache_read_tokens / input_tokens` over similar workloads on each side of a deploy. OpenAI handles cache routing automatically for the GPT-6 models. [OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching#prompt-cache-keys)

For local debugging with LangSmith, set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` only for a process running the synthetic [screening tests](../server/tests/model/test_screening.py). LangSmith traces can contain the model inputs and outputs. [LangChain tracing setup](https://docs.langchain.com/oss/python/integrations/llms/openai#credentials)

## Smoke checks

1. In a disposable Compose project without provider keys, run
   `docker compose up --build -d --wait web`. Open `/api/health` through the web
   service and match the web and API request IDs.
2. With the [test database](../README.md#develop-and-verify) configured, run the
   worker replay with pytest output capture disabled. Take a `run_id` from
   `run_queued` and follow it in the worker events in the test output.

   ```sh
   uv run --locked --python 3.12 --directory server python -m pytest -s tests/db/test_worker_replay.py
   ```
