import type { Run } from './types';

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
