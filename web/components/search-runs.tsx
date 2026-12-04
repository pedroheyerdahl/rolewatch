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
import { WorkspaceLink, workspaceHref } from './workspace-link';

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
  const recentRuns = runs?.filter((run) => run !== latestSearch) ?? [];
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
  const runCard = (run: Run, earlierPending = 0) => (
    <RunProgress
      key={run.id}
      run={run}
      latest={run === latestSearch}
      earlierPending={earlierPending}
      busy={busy}
      pendingAction={action && 'id' in action && action.id === run.id ? action.kind : undefined}
      onCancel={
        ACTIVE_RUN_PHASES.includes(run.phase) || run.phase === 'paused'
          ? () => runAction({ kind: 'cancel', id: run.id })
          : undefined
      }
      onScreeningPause={
        run.phase === 'screening' || run.phase === 'paused'
          ? (paused) => runAction({ kind: paused ? 'pause' : 'resume', id: run.id })
          : undefined
      }
    />
  );
  // Keep rows in one keyed list so polling can move the latest search without recreating its disclosure.
  const runRows = recentRuns.map((run) => runCard(run));
  if (latestSearch && runs) {
    if (runRows.length) {
      runRows.unshift(
        <h2 key="recent-runs-heading" className="run-history-label">
          Recent runs
        </h2>,
      );
    }
    const earlierPending = runs
      .slice(runs.indexOf(latestSearch) + 1)
      .reduce((count, run) => count + run.pending_assessments, 0);
    runRows.unshift(runCard(latestSearch, earlierPending));
  }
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
          <h2>{latestSearch ? 'Latest search' : 'Recent runs'}</h2>
          <WorkspaceLink className="button-link quiet" href={workspaceHref('schedule')}>
            Manage schedule
          </WorkspaceLink>
        </div>
        {historyQuery.isPending && !historyQuery.error && <p role="status">Loading search runs…</p>}
        {runs?.length === 0 && <p className="panel">No searches yet.</p>}
        {runRows}
      </section>
    </>
  );
}
