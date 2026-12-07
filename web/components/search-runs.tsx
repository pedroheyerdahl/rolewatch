'use client';

import { runsMessages } from '../lib/runs-messages';
import { useT } from './locale-provider';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';
import { api, jobCountsQuery, refreshQueries } from '../lib/api-client';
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
import { ApiErrorText, RetryAlert } from './workflow-feedback';
import Link from 'next/link';

function isActiveRun(run: Run) {
  return ACTIVE_RUN_PHASES.includes(run.phase) || run.phase === 'paused';
}

function hasRunWork(run: Run) {
  return isActiveRun(run) || run.pending_assessments > 0;
}

export function SearchRuns() {
  const t = useT(runsMessages);
  const queryClient = useQueryClient();
  const historyFetchedAt = useRef(0);
  const historyQuery = useQuery({
    queryKey: ['runs'],
    queryFn: async ({ signal }) => {
      const state = queryClient.getQueryState<Run[]>(['runs']);
      if (
        state?.data &&
        !state.isInvalidated &&
        Date.now() - historyFetchedAt.current < IDLE_RUN_POLL_MS
      ) {
        const active = (await api<Run[]>('runs?active_only=true', { signal })).filter(hasRunWork);
        const activeIds = new Set(active.map((run) => run.id));
        // A run no longer in progress needs its final results from history.
        if (!state.data.some((run) => hasRunWork(run) && !activeIds.has(run.id))) {
          return [...active, ...state.data.filter((run) => !activeIds.has(run.id))].sort(
            (a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id),
          );
        }
      }
      const history = await api<Run[]>('runs', { signal });
      historyFetchedAt.current = Date.now();
      return history;
    },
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
  const counts = jobCountsQuery();
  const { data: countsRevision } = useQuery({
    ...counts,
    enabled: false,
    select: (metadata) => metadata.inbox_revision,
  });
  useEffect(() => {
    if (countsRevision === undefined) return;
    const revision = BigInt(countsRevision);
    if (
      runs?.some((run) => run.inbox_revision !== undefined && BigInt(run.inbox_revision) > revision)
    ) {
      void refreshQueries(queryClient, jobCountsQuery().queryKey);
    }
  }, [countsRevision, queryClient, runs]);

  const latestSearch = runs?.find((run) => run.kind === 'search');
  const activeRuns = runs?.filter(isActiveRun) ?? [];
  const recentRuns = runs?.filter((run) => !isActiveRun(run)) ?? [];
  const activeSearch = runs?.some((run) => run.blocks_search);
  const retrySearch = latestSearch?.phase === 'error';
  const {
    mutate: runAction,
    isPending: busy,
    variables,
    data: acceptedSearchId,
    reset,
    error,
  } = useMutation({
    mutationFn: async (
      action: { kind: 'start' } | { kind: SearchRunAction; id: string },
    ): Promise<string | void> =>
      action.kind === 'start'
        ? startSearch(queryClient)
        : changeSearchRun(queryClient, action.id, action.kind),
  });
  const action = busy ? variables : undefined;
  const searchSeen = !!acceptedSearchId && runs?.some((run) => run.id === acceptedSearchId);
  useEffect(() => {
    if (searchSeen) reset();
  }, [searchSeen, reset]);
  const searchQueued = !!acceptedSearchId && !searchSeen;
  const runCard = (run: Run) => (
    <RunProgress
      key={run.id}
      run={run}
      latest={run === latestSearch}
      busy={busy}
      pendingAction={action && 'id' in action && action.id === run.id ? action.kind : undefined}
      onCancel={isActiveRun(run) ? () => runAction({ kind: 'cancel', id: run.id }) : undefined}
      onRetry={
        run.kind === 'rescreen' && run.phase === 'error'
          ? () => runAction({ kind: 'retry', id: run.id })
          : undefined
      }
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
      {t('Recent runs')}
    </h2>,
    ...recentRuns.map(runCard),
  ];
  return (
    <>
      <header className="app-toolbar runs-toolbar">
        <div>
          <h1>{t('Search runs')}</h1>
        </div>
        <div className="search-toolbar-actions" data-pending-action={busy || undefined}>
          {searchQueued && (
            <span role="status" className="search-activity">
              {t('Search queued')}
            </span>
          )}
          <button
            id="run-search"
            className={latestSearch && !retrySearch ? 'quiet' : undefined}
            disabled={busy || !!activeSearch || searchQueued}
            data-unavailable={activeSearch || searchQueued || undefined}
            aria-busy={action?.kind === 'start' || undefined}
            onClick={() => runAction({ kind: 'start' })}
          >
            {retrySearch ? t('Run search again') : t('Run search')}
          </button>
        </div>
      </header>
      {error && (
        <div className="error" role="alert">
          <ApiErrorText message={error.message} />
        </div>
      )}
      {historyQuery.error && (
        <RetryAlert
          error={historyQuery.error.message}
          label={t('Refresh')}
          onRetry={() => void historyQuery.refetch({ cancelRefetch: false })}
        />
      )}
      <section className="runs-page">
        <div className="run-history-heading">
          <h2>{t('Active')}</h2>
          <Link className="run-schedule-link" href="/settings/schedule">
            {t('Manage schedule')}
          </Link>
        </div>
        {historyQuery.isPending && !historyQuery.error && (
          <p role="status">{t('Loading search runs…')}</p>
        )}
        {runs && activeRuns.length === 0 && (
          <p className="search-outcomes">{t('No active runs.')}</p>
        )}
        {runs && runRows}
        {runs && recentRuns.length === 0 && (
          <p className="search-outcomes">
            {runs.length ? t('No recent runs.') : t('No searches yet.')}
          </p>
        )}
      </section>
    </>
  );
}
