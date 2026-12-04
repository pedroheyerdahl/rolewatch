import { useSearchParams } from 'next/navigation';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, jobMetadataQuery, send } from '../lib/api-client';
import { WorkspaceIcon } from './workspace-icon';
import { Popup } from './popup';
import type {
  SearchPreferencesData,
  JobBrowse,
  JobDetail,
  JobFacetName,
  Run,
  RunSummary,
} from '../lib/types';
import {
  jobStatusLabel,
  NOT_APPLIED,
  STATUSES,
  SUBMITTED,
  type ApplicationStage,
  type ApplicationStatus,
  type JobStatus,
} from '../lib/job-status';
import { JobCard } from './job-card';
import { JobFacet } from './job-facet';
import { RunProgress } from './run-progress';
import { MOBILE_WORKSPACE, SelectedJob } from './selected-job';
import { WorkspaceLink, workspaceHref } from './workspace-link';
import { waitsForScreeningBudget } from '../lib/run-state';
import { FeedbackCheck, RetryAlert } from './workflow-feedback';
import type { JOB_VIEWS } from './workspace-sidebar';
import { FirstSearch } from './first-search';

const JOBS_PER_PAGE = 10;
const POLL_INTERVAL = 3500;
const IDLE_POLL_INTERVAL = 30_000;
const NOTICE_DURATION = 8_000;
const ACTIVE_PHASES = ['queued', 'collecting', 'screening'];

function WorkspaceNotice({
  children,
  autoDismiss,
  onExpire,
  isError,
  recoverFocus,
}: {
  children: ReactNode;
  autoDismiss?: boolean;
  onExpire?: () => void;
  isError?: boolean;
  recoverFocus?: boolean;
}) {
  const message = useRef<HTMLDivElement>(null);
  const [focused, setFocused] = useState(false);
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    if (recoverFocus && document.activeElement === document.body) message.current?.focus();
  }, [recoverFocus]);
  useEffect(() => {
    if (!autoDismiss || focused || expired) return;
    const timeout = window.setTimeout(onExpire ?? (() => setExpired(true)), NOTICE_DURATION);
    return () => window.clearTimeout(timeout);
  }, [autoDismiss, expired, focused, onExpire]);

  if (expired) return null;
  return (
    <div
      ref={message}
      className={isError ? 'error' : 'notice job-action-feedback'}
      role={isError ? 'alert' : 'status'}
      tabIndex={isError ? undefined : -1}
      onFocus={() => setFocused(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false);
      }}
    >
      {children}
    </div>
  );
}

export function JobWorkspace({
  section,
  jobView,
}: {
  section: 'jobs' | 'runs';
  jobView: (typeof JOB_VIEWS)[number];
}) {
  const searchParams = useSearchParams();
  const requestedDays = searchParams.get('days');
  const days = requestedDays === '7' || requestedDays === '30' ? requestedDays : '';
  const filters = {
    title: searchParams.getAll('title'),
    place: searchParams.getAll('place'),
    status: searchParams
      .getAll('status')
      .filter(
        (value) =>
          STATUSES.some((status) => status === value) ||
          [
            'Needs review',
            'Ready to review',
            'Restored',
            'Screened out',
            'Incomplete',
            'Unknown',
          ].includes(value),
      ),
  };
  const queue = jobView.id;
  const q = searchParams.get('q') || '';
  const sort = searchParams.get('sort') === 'newest' ? 'newest' : 'recommended';
  const requestedPay = searchParams.get('pay');
  const pay = requestedPay === 'published' || requestedPay === 'undisclosed' ? requestedPay : '';
  const eligibility = searchParams.get('eligibility') || '';
  const query = new URLSearchParams({ queue });
  if (eligibility) query.set('eligibility', eligibility);
  if (q) query.set('q', q);
  if (pay) query.set('pay', pay);
  if (days) query.set('days', days);
  for (const [name, values] of Object.entries(filters)) {
    values.forEach((value) => query.append(name, value));
  }
  const filtersQuery = query.toString();
  const jobsQuery = `${filtersQuery}&sort=${sort}`;
  const viewKey = `${section}:${jobsQuery}`;
  const [pagination, setPagination] = useState({ viewKey, index: 0 });
  const page = pagination.viewKey === viewKey ? pagination.index : 0;
  const [selection, setSelection] = useState<{ viewKey: string; id: string } | null>(null);
  const activeSelection = selection?.viewKey === viewKey ? selection : null;
  const selectedId = activeSelection?.id;
  const jobList = useRef<HTMLElement>(null);
  const searchField = useRef<HTMLInputElement>(null);

  const queryClient = useQueryClient();
  const invalidate = useCallback(
    (...keys: string[][]) =>
      Promise.all(
        keys.map((queryKey) => {
          if (queryKey[0] !== 'jobs') return queryClient.invalidateQueries({ queryKey });

          const counts = { queryKey: ['jobs', 'counts'] };
          // Discard any count request that started before the change. Cards can refresh independently.
          void queryClient.cancelQueries(counts).then(() => queryClient.invalidateQueries(counts));
          return queryClient.invalidateQueries({ queryKey: ['jobs', 'browse'] });
        }),
      ),
    [queryClient],
  );
  const runView =
    section === 'runs'
      ? 'history'
      : section === 'jobs' && (queue === 'review' || queue === 'screened_out')
        ? queue
        : null;
  const historyQuery = useQuery({
    ...apiQuery<Run[]>('runs'),
    enabled: runView === 'history',
    subscribed: runView === 'history',
    refetchInterval: (query) =>
      runView !== 'history'
        ? false
        : query.state.data?.some(
              (run) =>
                run.current_assessment ||
                (run.phase !== 'paused' &&
                  !waitsForScreeningBudget(run) &&
                  (ACTIVE_PHASES.includes(run.phase) || run.pending_assessments > 0)),
            )
          ? POLL_INTERVAL
          : IDLE_POLL_INTERVAL,
  });
  const runs = historyQuery.data;
  const summaryQuery = useQuery({
    ...(runView === 'review'
      ? apiQuery<RunSummary>('runs/latest?include_onboarding=true', ['run-latest', 'onboarding'])
      : apiQuery<RunSummary>('runs/latest', ['run-latest'])),
    enabled: runView === 'review' || runView === 'screened_out',
    subscribed: runView === 'review' || runView === 'screened_out',
    refetchInterval: (query) =>
      query.state.data?.watching
        ? POLL_INTERVAL
        : runView === 'review'
          ? IDLE_POLL_INTERVAL
          : false,
  });
  const runSummary = summaryQuery.data;
  const watching = (runView === 'review' || runView === 'screened_out') && !!runSummary?.watching;
  const browseQuery = useQuery({
    ...apiQuery<JobBrowse>(
      `jobs/browse?${jobsQuery}&separate_counts=true&limit=${JOBS_PER_PAGE}&offset=${page * JOBS_PER_PAGE}`,
      ['jobs', 'browse', jobsQuery, String(page)],
    ),
    enabled: section === 'jobs',
    subscribed: section === 'jobs',
    refetchInterval: watching ? POLL_INTERVAL : false,
  });
  const listing = browseQuery.data;
  const metadataQuery = useQuery({
    ...jobMetadataQuery(filtersQuery),
    placeholderData: keepPreviousData,
    enabled: section === 'jobs',
    subscribed: section === 'jobs',
  });
  const metadata = metadataQuery.data;
  const jobs = listing?.jobs ?? null;
  const total = listing?.total ?? (metadataQuery.isPlaceholderData ? undefined : metadata?.total);
  const hasMore =
    listing?.has_more ??
    (listing?.total !== undefined && listing.total > (page + 1) * JOBS_PER_PAGE);
  const pageCount = total === undefined ? undefined : Math.ceil(total / JOBS_PER_PAGE);
  const firstId = jobs?.[0]?.id;

  useEffect(() => {
    if (!listing || listing.jobs.length || !page) return;
    const lastPage = pageCount && pageCount <= page ? pageCount - 1 : 0;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Recover an empty page without probing earlier offsets.
    setPagination({ viewKey, index: lastPage });
  }, [listing, page, pageCount, viewKey]);

  useEffect(() => {
    if (
      section === 'jobs' &&
      firstId &&
      !selectedId &&
      !window.matchMedia(MOBILE_WORKSPACE).matches
    ) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Select the first result for the desktop split view after loading.
      setSelection({ viewKey, id: firstId });
    }
  }, [firstId, section, selectedId, viewKey]);

  const summaryLoaded = !!runSummary;
  const finishedAt = runSummary?.latest?.finished_at;
  const lastRunStatus = useRef({ runView, watching, finishedAt, summaryLoaded });
  useEffect(() => {
    const previous = lastRunStatus.current;
    const finishedBetweenPolls = finishedAt && finishedAt !== previous.finishedAt;
    // Refresh final results even when no poll saw the run in progress.
    if (
      previous.runView === runView &&
      previous.summaryLoaded &&
      !watching &&
      (previous.watching || finishedBetweenPolls)
    ) {
      void invalidate(['jobs'], ['job']);
    }
    lastRunStatus.current = { runView, watching, finishedAt, summaryLoaded };
  }, [invalidate, runView, watching, finishedAt, summaryLoaded]);

  const [error, setError] = useState('');
  const [notice, setNotice] = useState<{
    text: string;
    jobId?: string;
    autoDismiss?: boolean;
    recoverFocus?: boolean;
    undo?:
      | { kind: 'decision'; id: string; version: string; eventId: number }
      | { kind: 'application'; id: string; eventId: number };
  } | null>(null);
  const clearNotice = useCallback(() => setNotice(null), []);

  const clearError = () => setError('');
  const refreshJob = (id: string) => invalidate(['job', id], ['jobs']);
  const {
    mutate: runAction,
    isPending: busy,
    variables: action,
  } = useMutation({
    mutationFn: ({ perform }: { target: string; perform: () => Promise<void> }) => perform(),
    onMutate: () => {
      clearError();
      setNotice((current) => (current?.undo ? current : null));
    },
    onError: (error) => setError(error.message),
  });

  const search = () =>
    runAction({
      target: 'workspace',
      perform: async () => {
        await send('runs', 'POST', { kind: 'search' });
        await invalidate(['runs'], ['run-latest'], ['jobs']);
      },
    });

  const changeRun = (id: string, action: 'cancel' | 'pause' | 'resume') =>
    runAction({
      target: 'workspace',
      perform: async () => {
        try {
          if (action === 'cancel') {
            await send(`runs/${id}/cancel`, 'POST', {});
            if (section === 'jobs') setNotice({ text: 'Run cancelled.' });
          } else {
            await send(`runs/${id}/screening`, 'PUT', { paused: action === 'pause' });
          }
        } finally {
          await invalidate(['runs'], ['run-latest'], ['jobs'], ['job']);
        }
      },
    });

  const keep = (job: JobDetail) =>
    runAction({
      target: job.id,
      perform: async () => {
        try {
          await send(`jobs/${job.id}/review`, 'POST', {
            decision: 'accept',
            version: job.version,
            note: '',
          });
          setNotice({ text: 'Job kept', jobId: job.id });
        } finally {
          await invalidate(['job', job.id], ['jobs'], ['run-latest']);
        }
      },
    });

  const application = (
    job: JobDetail,
    status: ApplicationStatus,
    closedAtStage?: ApplicationStage | null,
  ) =>
    runAction({
      target: job.id,
      perform: async () => {
        const recoverFocus = document.activeElement?.matches(':focus-visible');
        try {
          const update = {
            status,
            expected_status: job.status,
            closed_at_stage: closedAtStage,
            expected_event_id: job.application_event_id,
          };
          const { event_id } = await send<{ event_id?: number | null }>(
            `jobs/${job.id}/application`,
            'PATCH',
            update,
          );
          setNotice({
            jobId: job.id,
            text:
              status === SUBMITTED ? 'Application marked submitted' : 'Application status updated',
            recoverFocus,
            undo:
              event_id != null && status === SUBMITTED && job.status === NOT_APPLIED
                ? { kind: 'application', id: job.id, eventId: event_id }
                : undefined,
          });
        } finally {
          await refreshJob(job.id);
        }
      },
    });

  const companyAction = (job: JobDetail, action: 'watch' | 'avoid') =>
    runAction({
      target: job.id,
      perform: async () => {
        if (action === 'watch') {
          const result = await send<
            { mode: 'board' } | { mode: 'discovery'; criteria: SearchPreferencesData }
          >(`jobs/${job.id}/watch-company`, 'POST', {});
          if (result.mode === 'discovery') {
            await queryClient.cancelQueries({ queryKey: ['criteria'] });
            queryClient.setQueryData(['criteria'], result.criteria);
          }
          await invalidate(['companies']);
          setNotice({
            jobId: job.id,
            text:
              result.mode === 'board'
                ? `Watching ${job.company}.`
                : `Added ${job.company} to preferred employers.`,
          });
          return;
        }
        const recoverFocus = document.activeElement?.matches(':focus-visible');
        await send('companies/block', 'PUT', { name: job.company, blocked: true });
        await invalidate(['companies'], ['jobs']);
        setSelection((current) =>
          current?.viewKey === viewKey &&
          jobs?.some((row) => row.id === current.id && row.company === job.company)
            ? null
            : current,
        );
        setNotice({
          recoverFocus,
          text: `Jobs from ${job.company} are now hidden from the Job inbox and Screened out.`,
        });
      },
    });

  const decide = (
    action: 'skip' | 'restore',
    reason: string,
    id: string,
    version: string,
    expected_status: JobStatus,
  ) =>
    runAction({
      target: id,
      perform: async () => {
        const recoverFocus = document.activeElement?.matches(':focus-visible');
        try {
          const { decision_id } = await send<{ decision_id?: number }>(
            `jobs/${id}/${action}`,
            'POST',
            { version, reason, expected_status },
          );
          await invalidate(['jobs'], ['job', id], ['screening-feedback']);
          setSelection((current) =>
            current?.viewKey === viewKey && current.id === id ? null : current,
          );
          setNotice({
            text: action === 'skip' ? 'Moved to Skipped.' : 'Restored to Job inbox.',
            recoverFocus,
            autoDismiss: action === 'skip',
            undo: decision_id ? { kind: 'decision', id, version, eventId: decision_id } : undefined,
          });
        } catch (error) {
          await refreshJob(id);
          throw error;
        }
      },
    });

  const undo = () => {
    if (!notice?.undo) return;
    const undo = notice.undo;
    const recoverFocus = document.activeElement?.matches(':focus-visible');
    runAction({
      target: 'workspace',
      perform: async () => {
        try {
          if (undo.kind === 'decision') {
            await send(`jobs/${undo.id}/undo`, 'POST', {
              version: undo.version,
              decision_id: undo.eventId,
            });
          } else {
            await send(`jobs/${undo.id}/application`, 'PATCH', {
              status: NOT_APPLIED,
              expected_status: SUBMITTED,
              expected_event_id: undo.eventId,
            });
          }
          setNotice({
            text: undo.kind === 'decision' ? 'Decision undone.' : 'Application status restored.',
            jobId: undo.kind === 'application' ? undo.id : undefined,
            recoverFocus,
          });
        } finally {
          await invalidate(['job', undo.id], ['jobs'], ['screening-feedback']);
        }
      },
    });
  };

  const dismissFirstSearch = () =>
    runAction({
      target: 'workspace',
      perform: async () => {
        await send('onboarding/dismiss', 'POST', {});
        await invalidate(['run-latest']);
      },
    });

  const visibleQueries =
    section === 'runs'
      ? [historyQuery]
      : [browseQuery, metadataQuery, ...(runView ? [summaryQuery] : [])];
  const queryError = visibleQueries.find((query) => query.error)?.error?.message;

  function clearSelection() {
    clearError();
    setSelection(null);
  }

  function closeDetails() {
    const card = jobList.current?.querySelector<HTMLButtonElement>('button[aria-pressed="true"]');
    clearSelection();
    // The card becomes focusable after the phone layout shows the queue again.
    requestAnimationFrame(() => (card ?? jobList.current)?.focus());
  }

  function clearFilters() {
    clearSelection();
    requestAnimationFrame(() => searchField.current?.focus());
  }

  function changePage(index: number) {
    clearSelection();
    setPagination({ viewKey, index });
    jobList.current?.scrollIntoView({ block: 'start' });
  }

  function changeFilter(
    name: JobFacetName | 'days' | 'q' | 'sort' | 'pay' | 'eligibility',
    values: string[],
  ) {
    const query = new URLSearchParams(window.location.search);
    query.set('queue', queue);
    query.delete(name);
    values.forEach((value) => query.append(name, value));
    clearSelection();
    window.history.pushState(null, '', `/app?${query}`);
  }

  const otherFilters =
    filters.title.length +
    filters.place.length +
    Number(!!pay) +
    Number(!!eligibility) +
    Number(!!days);
  const menuFilterCount = otherFilters + (queue === 'review' ? filters.status.length : 0);
  const filtered = !!(otherFilters || filters.status.length || q);
  const statusFilter = (
    <JobFacet
      label="Status"
      optionLabel={jobStatusLabel}
      options={metadata?.facets.status}
      selected={filters.status}
      onChange={(values) => changeFilter('status', values)}
    />
  );
  const clearFiltersUrl = `/app?${new URLSearchParams({ queue, sort })}`;
  const latest =
    runSummary?.latest_search === undefined ? runSummary?.latest : runSummary.latest_search;
  const activeSearch =
    section === 'runs'
      ? runs?.some((run) => run.kind === 'search' && ACTIVE_PHASES.includes(run.phase))
      : latest && ACTIVE_PHASES.includes(latest.phase);
  const activeInboxRunId = runSummary?.active_run_id;
  const latestSearch = runs?.find((run) => run.kind === 'search');
  const retrySearch = latestSearch?.phase === 'error';
  const secondarySearch =
    section === 'jobs' ? filtered || !!jobs?.length : !!latestSearch && !retrySearch;
  const recentRuns = runs?.filter((run) => run !== latestSearch) ?? [];
  const runCard = (run: Run, earlierPending = 0) => (
    <RunProgress
      key={run.id}
      run={run}
      latest={run === latestSearch}
      earlierPending={earlierPending}
      busy={busy}
      onCancel={
        ACTIVE_PHASES.includes(run.phase) || run.phase === 'paused'
          ? () => changeRun(run.id, 'cancel')
          : undefined
      }
      onScreeningPause={
        run.phase === 'screening' || run.phase === 'paused'
          ? (paused) => changeRun(run.id, paused ? 'pause' : 'resume')
          : undefined
      }
    />
  );
  const onboarding = runView === 'review' ? runSummary?.onboarding : undefined;
  const showFirstSearch =
    onboarding && !onboarding.hidden && !onboarding.search_completed && jobs !== null;
  const firstSearchOwnsInbox = showFirstSearch && jobs?.length === 0 && !filtered && !notice;
  const activity = activeSearch ? 'Search in progress' : watching ? 'Updates in progress' : '';
  const caughtUp = summaryQuery.isSuccess && !activity;
  const emptyInboxTitle = activity
    ? 'No jobs to review yet'
    : caughtUp
      ? 'You’re all caught up'
      : 'No jobs to review';
  const showFeedbackInDetails = !!notice?.jobId && notice.jobId === selectedId;
  const actionFeedback = notice && (
    <WorkspaceNotice
      key={notice.undo ? `${notice.undo.kind}:${notice.undo.eventId}` : notice.text}
      recoverFocus={notice.recoverFocus && !busy}
      autoDismiss={notice.autoDismiss}
      onExpire={clearNotice}
    >
      <FeedbackCheck />
      <span className="job-feedback-text">{notice.text}</span>
      {notice.undo && (
        <button className="quiet" disabled={busy} onClick={undo}>
          Undo
        </button>
      )}
      <button className="icon-button" aria-label="Dismiss message" onClick={clearNotice}>
        ×
      </button>
    </WorkspaceNotice>
  );
  return (
    <>
      <header className="app-toolbar">
        <div>
          <h1>{section === 'runs' ? 'Search runs' : jobView.label}</h1>
        </div>
        {((section === 'jobs' && queue === 'review') || section === 'runs') && (
          <div className="search-toolbar-actions">
            {section === 'jobs' && !firstSearchOwnsInbox && (
              <span className={activity ? 'search-activity' : 'sr-only'} role="status">
                {activity}
              </span>
            )}
            {!firstSearchOwnsInbox && (
              <button
                id="run-search"
                className={secondarySearch ? 'quiet' : undefined}
                disabled={busy || !!activeSearch}
                onClick={search}
              >
                {retrySearch ? 'Run search again' : 'Run search'}
              </button>
            )}
            {section === 'jobs' && activeInboxRunId && (
              <button
                type="button"
                className="quiet"
                disabled={busy}
                onClick={() => changeRun(activeInboxRunId, 'cancel')}
              >
                Cancel run
              </button>
            )}
          </div>
        )}
      </header>
      {error && action?.target === 'workspace' && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {queryError && (
        <RetryAlert
          error={queryError}
          label="Refresh"
          onRetry={() => {
            for (const query of visibleQueries) {
              if (query.error) void query.refetch({ cancelRefetch: false });
            }
          }}
        />
      )}
      {runView === 'review' && !firstSearchOwnsInbox && latest?.phase === 'error' && (
        <WorkspaceNotice key={latest.created_at} autoDismiss isError>
          <span>
            Search failed. <WorkspaceLink href={workspaceHref('runs')}>Search runs</WorkspaceLink>
          </span>
        </WorkspaceNotice>
      )}
      {showFirstSearch && (
        <FirstSearch
          status={onboarding}
          phase={latest?.phase}
          busy={busy}
          searching={!!activeSearch}
          onRun={search}
          onDismiss={dismissFirstSearch}
        />
      )}

      {section === 'jobs' && !firstSearchOwnsInbox && (
        <>
          <div className="jobs-filters" role="group" aria-label="Filter jobs">
            <form
              key={queue + q}
              role="search"
              onSubmit={(event) => {
                event.preventDefault();
                const term = String(new FormData(event.currentTarget).get('q') || '').trim();
                changeFilter('q', term ? [term] : []);
              }}
            >
              <input
                ref={searchField}
                type="search"
                name="q"
                defaultValue={q}
                aria-label="Search titles or companies"
                placeholder="Title or company"
                onChange={(event) => {
                  if (!event.target.value && q) changeFilter('q', []);
                }}
              />
              <button type="submit" aria-label="Search jobs">
                <WorkspaceIcon name="search" />
              </button>
            </form>
            {queue !== 'review' && statusFilter}
            <Popup className="more-filters">
              <summary
                aria-label={menuFilterCount ? `Filters, ${menuFilterCount} selected` : 'Filters'}
              >
                <WorkspaceIcon name="filters" /> Filters
                {menuFilterCount > 0 && (
                  <span className="filter-count" aria-hidden="true">
                    {menuFilterCount}
                  </span>
                )}
              </summary>
              <div className="popup-panel filter-options">
                {queue === 'review' && statusFilter}
                <JobFacet
                  label="Title"
                  options={metadata?.facets.title}
                  selected={filters.title}
                  searchable
                  onChange={(values) => changeFilter('title', values)}
                />
                <JobFacet
                  label="Location"
                  options={metadata?.facets.place}
                  selected={filters.place}
                  searchable
                  onChange={(values) => changeFilter('place', values)}
                />
                <label className="filter-field">
                  Work eligibility
                  <select
                    aria-label="Work eligibility"
                    value={eligibility}
                    onChange={(e) =>
                      changeFilter('eligibility', e.target.value ? [e.target.value] : [])
                    }
                  >
                    <option value="">Any eligibility</option>
                    <option value="eligible">Eligible location</option>
                    <option value="unknown">Unclear location</option>
                    <option value="excluded">Location excluded</option>
                  </select>
                </label>
                <label className="filter-field">
                  Pay disclosure
                  <select
                    aria-label="Pay disclosure"
                    value={pay}
                    onChange={(e) => changeFilter('pay', e.target.value ? [e.target.value] : [])}
                  >
                    <option value="">Any pay</option>
                    <option value="published">Published pay</option>
                    <option value="undisclosed">Undisclosed pay</option>
                  </select>
                </label>
                <label className="filter-field">
                  Date
                  <select
                    aria-label="Date"
                    value={days}
                    onChange={(event) =>
                      changeFilter(
                        'days',
                        event.currentTarget.value ? [event.currentTarget.value] : [],
                      )
                    }
                  >
                    <option value="">Any date</option>
                    <option value="7">Last 7 days</option>
                    <option value="30">Last 30 days</option>
                  </select>
                </label>
              </div>
            </Popup>
            {filtered && (
              <WorkspaceLink
                className="clear-job-filters"
                href={clearFiltersUrl}
                onNavigate={clearFilters}
              >
                Clear filters
              </WorkspaceLink>
            )}
          </div>
          <div className="list-heading">
            <span>
              {total === undefined
                ? listing
                  ? 'Roles'
                  : 'Loading roles…'
                : `${total} ${total === 1 ? 'role' : 'roles'}`}
            </span>
            {queue === 'review' && (
              <div className="sort-controls">
                <label>
                  Sort by{' '}
                  <select
                    value={sort}
                    aria-describedby={sort === 'recommended' ? 'recommended-sort-help' : undefined}
                    onChange={(e) => changeFilter('sort', [e.target.value])}
                  >
                    <option value="recommended">Recommended</option>
                    <option value="newest">Newest posting</option>
                  </select>
                </label>
                {sort === 'recommended' && (
                  <Popup className="sort-help">
                    <summary aria-label="How Recommended sorting works">
                      <WorkspaceIcon name="info" />
                    </summary>
                    <p id="recommended-sort-help" className="popup-panel">
                      Recommended sorts by overall fit, then by role match, requirements, location
                      eligibility, pay, and target level.
                    </p>
                  </Popup>
                )}
              </div>
            )}
            {(queue === 'screened_out' || queue === 'skipped') && (
              <WorkspaceLink href={workspaceHref('feedback')}>Screening feedback</WorkspaceLink>
            )}
          </div>
          <div className="workspace" data-detail-open={activeSelection ? '' : undefined}>
            <section ref={jobList} className="jobs-list" aria-label={jobView.label} tabIndex={-1}>
              {!showFeedbackInDetails && actionFeedback}
              {jobs === null ? (
                <p className="empty-inline" role="status">
                  Loading jobs…
                </p>
              ) : jobs.length ? (
                jobs.map((job) => (
                  <JobCard
                    key={job.id}
                    job={job}
                    selected={selectedId === job.id}
                    onOpen={() => {
                      clearError();
                      setSelection({ viewKey, id: job.id });
                    }}
                  />
                ))
              ) : (
                <div className="jobs-empty">
                  <h2>
                    {filtered
                      ? 'No jobs match these filters'
                      : queue === 'review'
                        ? emptyInboxTitle
                        : queue === 'applications'
                          ? 'No applications yet'
                          : queue === 'screened_out'
                            ? 'No screened-out jobs'
                            : 'No jobs yet'}
                  </h2>
                  {filtered ? (
                    <WorkspaceLink href={clearFiltersUrl} onNavigate={clearFilters}>
                      Clear filters
                    </WorkspaceLink>
                  ) : (
                    queue === 'review' &&
                    (activity || caughtUp) && (
                      <>
                        <p role="status">
                          {activity
                            ? 'New results will appear here as screening finishes.'
                            : latest?.phase === 'partial'
                              ? 'Some sources or openings couldn’t be checked.'
                              : 'No jobs to review right now.'}
                        </p>
                        {caughtUp && latest?.phase === 'partial' && (
                          <WorkspaceLink href={workspaceHref('runs')}>
                            View Search runs
                          </WorkspaceLink>
                        )}
                        {caughtUp && latest?.phase === 'ready' && (
                          <WorkspaceLink href={workspaceHref('search-preferences')}>
                            Review search preferences
                          </WorkspaceLink>
                        )}
                      </>
                    )
                  )}
                </div>
              )}
              {listing && (page > 0 || hasMore) && (
                <nav className="pagination" aria-label="Job pages">
                  <button
                    className="quiet"
                    disabled={page === 0}
                    onClick={() => changePage(page - 1)}
                  >
                    Previous
                  </button>
                  <span aria-live="polite">
                    Page {page + 1}
                    {pageCount !== undefined &&
                      (hasMore ? page + 1 < pageCount : page + 1 === pageCount) &&
                      ` of ${pageCount}`}
                  </span>
                  <button
                    className="quiet"
                    disabled={!hasMore}
                    onClick={() => changePage(page + 1)}
                  >
                    Next
                  </button>
                </nav>
              )}
            </section>
            {activeSelection ? (
              <SelectedJob
                key={activeSelection.id}
                id={activeSelection.id}
                pollInterval={watching ? POLL_INTERVAL : false}
                busy={busy}
                actionError={action?.target === activeSelection.id ? error : ''}
                onClose={closeDetails}
                actionFeedback={showFeedbackInDetails ? actionFeedback : null}
                onKeep={keep}
                onApplication={application}
                onDecide={decide}
                onCompanyAction={queue === 'review' ? companyAction : undefined}
              />
            ) : jobs?.length ? (
              <aside className="job-detail" aria-label="Job details">
                <div className="job-detail-empty">
                  <h3>Select a job</h3>
                </div>
              </aside>
            ) : null}
          </div>
        </>
      )}

      {section === 'runs' && (
        <section className="runs-page">
          <div className="run-history-heading">
            <h2>{latestSearch ? 'Latest search' : 'Recent runs'}</h2>
            <WorkspaceLink className="button-link quiet" href={workspaceHref('schedule')}>
              Manage schedule
            </WorkspaceLink>
          </div>
          {historyQuery.isPending && !queryError && <p role="status">Loading search runs…</p>}
          {runs?.length === 0 && <p className="panel">No searches yet.</p>}
          {latestSearch &&
            runCard(
              latestSearch,
              runs
                ?.slice(runs.indexOf(latestSearch) + 1)
                .reduce((count, run) => count + run.pending_assessments, 0),
            )}
          {latestSearch && recentRuns.length > 0 && (
            <h2 className="run-history-label">Recent runs</h2>
          )}
          {recentRuns.map((run) => runCard(run))}
        </section>
      )}
    </>
  );
}
