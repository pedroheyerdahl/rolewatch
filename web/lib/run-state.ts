import type { QueryClient } from '@tanstack/react-query';
import { apiQuery, invalidateJobs, refreshQueries, send } from './api-client';
import type { Run, RunSummary } from './types';

export const ACTIVE_RUN_PHASES: Run['phase'][] = ['queued', 'collecting', 'screening'];
export const ACTIVE_RUN_POLL_MS = 3500;
export const IDLE_RUN_POLL_MS = 30_000;
export const inboxRunSummaryQuery = apiQuery<RunSummary>('runs/latest?include_onboarding=true', [
  'run-latest',
  'onboarding',
]);
export const runSummaryQuery = apiQuery<RunSummary>('runs/latest', ['run-latest']);

export function runSummaryQueryFor(inInbox: boolean) {
  return inInbox ? inboxRunSummaryQuery : runSummaryQuery;
}

/** A run that is working or paused, as opposed to finished. */
export function isRunInProgress(phase: Run['phase']) {
  return ACTIVE_RUN_PHASES.includes(phase) || phase === 'paused';
}

export const RUN_PHASES = {
  queued: 'Queued',
  collecting: 'Collecting openings',
  screening: 'Screening',
  paused: 'Screening paused',
  ready: 'Search complete',
  partial: 'Completed with issues',
  error: 'Search failed',
  cancelled: 'Cancelled',
} as const satisfies Record<Run['phase'], string>;

export function waitsForScreeningBudget(run: Run) {
  return (
    run.phase !== 'paused' &&
    Boolean(run.screening_resumes_at) &&
    run.screening_budget_deferred === run.pending_assessments
  );
}

export function invalidateRuns(queryClient: QueryClient) {
  void queryClient.invalidateQueries({ queryKey: ['runs'] });
  void queryClient.invalidateQueries({ queryKey: ['run-latest'] });
}

export async function startSearch(queryClient: QueryClient) {
  const run = await send<Pick<Run, 'id' | 'created_at' | 'finished_at' | 'phase'>>('runs', 'POST', {
    kind: 'search',
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  });
  const inboxKey = inboxRunSummaryQuery.queryKey;
  await queryClient.cancelQueries({ queryKey: inboxKey });
  queryClient.setQueryData<RunSummary>(inboxKey, (summary) =>
    summary && summary.active_run_id !== run.id
      ? {
          ...summary,
          latest_search: run,
          search_running: true,
          active_run_id: null,
          watching: true,
          polling: true,
        }
      : summary,
  );
  invalidateRuns(queryClient);
  return run.id;
}

export type SearchRunAction = 'cancel' | 'pause' | 'resume' | 'retry';

export async function changeSearchRun(
  queryClient: QueryClient,
  id: string,
  action: SearchRunAction,
  onSuccess?: () => void,
) {
  try {
    let phase: Run['phase'];
    if (action === 'cancel' || action === 'retry') {
      await send(`runs/${id}/${action}`, 'POST', {});
      phase = action === 'cancel' ? 'cancelled' : 'queued';
    } else {
      ({ phase } = await send<{ phase: Run['phase'] }>(`runs/${id}/screening`, 'PUT', {
        paused: action === 'pause',
      }));
    }
    await queryClient.cancelQueries({ queryKey: ['runs'] });
    queryClient.setQueryData<Run[]>(['runs'], (runs) =>
      runs?.map((run) =>
        run.id === id
          ? { ...run, phase, blocks_search: phase === 'screening' && run.blocks_search }
          : run,
      ),
    );
    if (action === 'cancel') {
      await queryClient.cancelQueries({ queryKey: ['run-latest'] });
      queryClient.setQueriesData<RunSummary>({ queryKey: ['run-latest'] }, (summary) => {
        if (summary?.active_run_id !== id) return summary;
        return { ...summary, active_run_id: null };
      });
    }
    onSuccess?.();
  } finally {
    invalidateRuns(queryClient);
    if (action === 'cancel') {
      void invalidateJobs(queryClient);
      void refreshQueries(queryClient, ['job']);
    }
  }
}
