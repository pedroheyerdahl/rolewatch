import type { QueryClient } from '@tanstack/react-query';
import { invalidateJobs, refreshQueries, send } from './api-client';
import type { Run, RunSummary } from './types';

export const ACTIVE_RUN_PHASES: Run['phase'][] = ['queued', 'collecting', 'screening'];
export const ACTIVE_RUN_POLL_MS = 3500;
export const IDLE_RUN_POLL_MS = 30_000;

export const RUN_PHASES = {
  queued: 'Queued',
  collecting: 'Collecting openings',
  screening: 'Screening',
  paused: 'Screening paused',
  ready: 'Search complete',
  partial: 'Completed with issues',
  error: 'Search failed',
  cancelled: 'Cancelled',
} satisfies Record<Run['phase'], string>;

export function waitsForScreeningBudget(run: Run) {
  return (
    run.phase !== 'paused' &&
    Boolean(run.screening_resumes_at) &&
    run.screening_budget_deferred === run.pending_assessments
  );
}

function invalidateRuns(queryClient: QueryClient) {
  void queryClient.invalidateQueries({ queryKey: ['runs'] });
  void queryClient.invalidateQueries({ queryKey: ['run-latest'] });
}

export async function startSearch(queryClient: QueryClient) {
  const run = await send<Pick<Run, 'id' | 'created_at' | 'finished_at' | 'phase'>>('runs', 'POST', {
    kind: 'search',
  });
  const inboxKey = ['run-latest', 'onboarding'];
  await queryClient.cancelQueries({ queryKey: inboxKey });
  queryClient.setQueryData<RunSummary>(inboxKey, (summary) =>
    summary && summary.active_run_id !== run.id
      ? {
          ...summary,
          latest_search: run,
          active_run_id: run.id,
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
      runs?.map((run) => (run.id === id ? { ...run, phase } : run)),
    );
    if (action === 'cancel') {
      await queryClient.cancelQueries({ queryKey: ['run-latest'] });
      queryClient.setQueriesData<RunSummary>({ queryKey: ['run-latest'] }, (summary) => {
        if (summary?.active_run_id !== id) return summary;
        // The active search is always preferred in the summary used by the inbox.
        const latestSearch = summary.latest_search;
        return {
          ...summary,
          active_run_id: null,
          latest_search:
            latestSearch && ACTIVE_RUN_PHASES.includes(latestSearch.phase)
              ? { ...latestSearch, phase: 'cancelled' }
              : latestSearch,
        };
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
