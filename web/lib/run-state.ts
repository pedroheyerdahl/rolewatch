import type { QueryClient } from '@tanstack/react-query';
import { invalidateJobs, send } from './api-client';
import type { Run } from './types';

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
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: ['runs'] }),
    queryClient.invalidateQueries({ queryKey: ['run-latest'] }),
    invalidateJobs(queryClient),
  ]);
}

export async function startSearch(queryClient: QueryClient) {
  await send('runs', 'POST', { kind: 'search' });
  await invalidateRuns(queryClient);
}

export type SearchRunAction = 'cancel' | 'pause' | 'resume';

export async function changeSearchRun(
  queryClient: QueryClient,
  id: string,
  action: SearchRunAction,
  onSuccess?: () => void,
) {
  try {
    if (action === 'cancel') {
      await send(`runs/${id}/cancel`, 'POST', {});
    } else {
      await send(`runs/${id}/screening`, 'PUT', { paused: action === 'pause' });
    }
    onSuccess?.();
  } finally {
    await Promise.all([
      invalidateRuns(queryClient),
      queryClient.invalidateQueries({ queryKey: ['job'] }),
    ]);
  }
}
