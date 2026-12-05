'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery } from '../lib/api-client';
import {
  ACTIVE_RUN_PHASES,
  ACTIVE_RUN_POLL_MS,
  changeSearchRun,
  IDLE_RUN_POLL_MS,
  startSearch,
  waitsForScreeningBudget,
  type SearchRunAction,
} from '../lib/run-state';
import type { Run } from '../lib/types';
import { RunProgress } from './run-progress';
import { RetryAlert } from './workflow-feedback';
import Link from 'next/link';

function isActiveRun(run: Run) {
  return ACTIVE_RUN_PHASES.includes(run.phase) || run.phase === 'paused';
}

export function SearchRuns() {
  const queryClient = useQueryClient();
  const historyQuery = useQuery({
    ...apiQuery<Run[]>('runs'),
    refetchInterval: (query) =>
      query.state.data?.some(
        (run) =>
          run.current_assessment ||
          (run.phase !== 'paused' &&
            !waitsForScreeningBudget(run) &&
            (ACTIVE_RUN_PHASES.includes(run.phase) || run.pending_assessments > 0)),
      )
        ? ACTIVE_RUN_POLL_MS
        : IDLE_RUN_POLL_MS,
  });
  const runs = historyQuery.data;
  const latestSearch = runs?.find((run) => run.kind === 'search');
  const activeRuns = runs?.filter(isActiveRun) ?? [];
  const recentRuns = runs?.filter((run) => !isActiveRun(run)) ?? [];
  const activeSearch = runs?.some(
    (run) => run.kind === 'search' && ACTIVE_RUN_PHASES.includes(run.phase),
  );
  const retrySearch = latestSearch?.phase === 'error';
  const {
    mutate: runAction,
    isPending: busy,
    variables,
    error,
  } = useMutation({
    mutationFn: (action: { kind: 'start' } | { kind: SearchRunAction; id: string }) =>
      action.kind === 'start'
        ? startSearch(queryClient)
        : changeSearchRun(queryClient, action.id, action.kind),
  });
  const action = busy ? variables : undefined;
  const runCard = (run: Run) => (
    <RunProgress
      key={run.id}
      run={run}
      latest={run === latestSearch}
      busy={busy}
      pendingAction={action && 'id' in action && action.id === run.id ? action.kind : undefined}
      onCancel={isActiveRun(run) ? () => runAction({ kind: 'cancel', id: run.id }) : undefined}
      onScreeningPause={
        run.phase === 'screening' || run.phase === 'paused'
          ? (paused) => runAction({ kind: paused ? 'pause' : 'resume', id: run.id })
          : undefined
      }
    />
  );
  // Keep a single keyed list so a run retains focus and disclosure state as it moves to Recent runs.
  const runRows = [
    ...activeRuns.map(runCard),
    <h2 key="recent-runs-heading" className="run-history-label">
      Recent runs
    </h2>,
    ...recentRuns.map(runCard),
  ];
  return (
    <>
      <header className="app-toolbar runs-toolbar">
        <div>
          <h1>Search runs</h1>
        </div>
        <div className="search-toolbar-actions" data-pending-action={busy || undefined}>
          <button
            id="run-search"
            className={latestSearch && !retrySearch ? 'quiet' : undefined}
            disabled={busy || !!activeSearch}
            data-unavailable={activeSearch || undefined}
            aria-busy={action?.kind === 'start' || undefined}
            onClick={() => runAction({ kind: 'start' })}
          >
            {retrySearch ? 'Run search again' : 'Run search'}
          </button>
        </div>
      </header>
      {error && (
        <div className="error" role="alert">
          {error.message}
        </div>
      )}
      {historyQuery.error && (
        <RetryAlert
          error={historyQuery.error.message}
          label="Refresh"
          onRetry={() => void historyQuery.refetch({ cancelRefetch: false })}
        />
      )}
      <section className="runs-page">
        <div className="run-history-heading">
          <h2>Active</h2>
          <Link className="run-schedule-link" href="/settings/schedule">
            Manage schedule
          </Link>
        </div>
        {historyQuery.isPending && !historyQuery.error && <p role="status">Loading search runs…</p>}
        {runs && activeRuns.length === 0 && <p className="search-outcomes">No active runs.</p>}
        {runs && runRows}
        {runs && recentRuns.length === 0 && (
          <p className="search-outcomes">{runs.length ? 'No recent runs.' : 'No searches yet.'}</p>
        )}
      </section>
    </>
  );
}
