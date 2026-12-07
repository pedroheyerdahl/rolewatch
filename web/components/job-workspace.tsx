'use client';

import { useT, useTranslateText } from './locale-provider';
import { jobMessages } from '../lib/job-messages';
import type { MessageValues } from '../lib/locale';
import { workspaceMessages } from '../lib/workspace-messages';

import { useSearchParams } from 'next/navigation';
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  apiQuery,
  invalidateJobs,
  jobMetadataQuery,
  refreshQueries,
  send,
} from '../lib/api-client';
import { WorkspaceIcon } from './workspace-icon';
import { Popup } from './popup';
import { InboxFeedback } from './product-feedback';
import type {
  SearchPreferencesData,
  JobBrowse,
  JobDetail,
  JobFacetName,
  JobRow,
  RunSummary,
} from '../lib/types';
import {
  jobStatusLabel,
  NOT_APPLIED,
  STATUSES,
  SUBMITTED,
  type ApplicationStage,
  type ApplicationStatus,
} from '../lib/job-status';
import {
  ACTIVE_RUN_PHASES,
  ACTIVE_RUN_POLL_MS,
  changeSearchRun,
  IDLE_RUN_POLL_MS,
  startSearch,
} from '../lib/run-state';
import { JobCard } from './job-card';
import { JobFacet } from './job-facet';
import {
  MOBILE_WORKSPACE,
  SelectedJob,
  type CompanyAction,
  type JobAction,
  type ReviewDecision,
} from './selected-job';
import Link, { type LinkProps } from 'next/link';
import { ApiErrorText, FeedbackCheck, RetryAlert } from './workflow-feedback';
import { JOB_VIEWS } from './workspace-sidebar';
import { FirstSearch } from './first-search';

const JOBS_PER_PAGE = 10;
const NOTICE_DURATION = 8_000;

function WorkspaceNotice({
  children,
  autoDismiss,
  onExpire,
  isError,
  recoverFocus,
  reveal,
}: {
  children: ReactNode;
  autoDismiss?: boolean;
  onExpire?: () => void;
  isError?: boolean;
  recoverFocus?: boolean;
  reveal?: boolean;
}) {
  const message = useRef<HTMLDivElement>(null);
  const [focused, setFocused] = useState(false);
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    if (reveal) message.current?.scrollIntoView({ block: 'nearest' });
    if (recoverFocus && document.activeElement === document.body)
      message.current?.focus({ preventScroll: reveal });
  }, [recoverFocus, reveal]);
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

export function JobWorkspace({ queue }: { queue: keyof typeof JOB_VIEWS }) {
  const t = useT(jobMessages);
  const text = useTranslateText(jobMessages);
  const workspaceText = useT(workspaceMessages);
  const jobView = JOB_VIEWS[queue];
  const inInbox = queue === 'review';
  const applicationView = queue === 'applications';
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
          ['Needs review', 'Ready to review', 'Restored', 'Screened out', 'Closed'].includes(value),
      ),
  };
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
  const viewKey = `jobs:${jobsQuery}`;
  const [pagination, setPagination] = useState({ viewKey, index: 0 });
  const page = pagination.viewKey === viewKey ? pagination.index : 0;
  const [selection, setSelection] = useState<{
    viewKey: string;
    id: string;
    cardId?: string;
  } | null>(null);
  const activeSelection = selection?.viewKey === viewKey ? selection : null;
  const selectedId = activeSelection?.id;
  const jobList = useRef<HTMLElement>(null);
  const searchField = useRef<HTMLInputElement>(null);
  const focusSearchAfterClear = useRef(false);
  const restoreResultsFocus = useRef(false);
  const trackEmptySearchFocus = useCallback((button: HTMLButtonElement | null) => {
    if (!button) return;
    return () => {
      // Capture focus before the empty panel is removed.
      restoreResultsFocus.current = document.activeElement === button;
    };
  }, []);

  useEffect(() => {
    if (!focusSearchAfterClear.current) return;
    focusSearchAfterClear.current = false;
    searchField.current?.focus();
  }, [searchParams]);

  const queryClient = useQueryClient();
  const refreshJobs = useCallback(
    (...keys: string[][]) => {
      void invalidateJobs(queryClient);
      for (const queryKey of keys) void refreshQueries(queryClient, queryKey);
    },
    [queryClient],
  );
  const runView = queue === 'review' || queue === 'screened_out' ? queue : null;
  const summaryQuery = useQuery({
    ...(runView === 'review'
      ? apiQuery<RunSummary>('runs/latest?include_onboarding=true', ['run-latest', 'onboarding'])
      : apiQuery<RunSummary>('runs/latest', ['run-latest'])),
    enabled: !!runView,
    subscribed: !!runView,
    refetchInterval: ({ state }) =>
      state.data?.polling
        ? ACTIVE_RUN_POLL_MS
        : runView === 'review' || state.data?.watching
          ? IDLE_RUN_POLL_MS
          : false,
  });
  const runSummary = summaryQuery.data;
  const watching = !!runView && !!runSummary?.watching;
  const inboxRevision = runSummary?.inbox_revision;
  const browseQueryKey = ['jobs', 'browse', jobsQuery, String(page)];
  const browseQuery = useQuery(
    apiQuery<JobBrowse>(
      `jobs/browse?${jobsQuery}&separate_counts=true&limit=${JOBS_PER_PAGE}&offset=${page * JOBS_PER_PAGE}`,
      browseQueryKey,
    ),
  );
  const listing = browseQuery.data;
  const metadataQuery = useQuery({
    ...jobMetadataQuery(filtersQuery),
    placeholderData: keepPreviousData,
  });
  const metadata = metadataQuery.data;
  const jobs = listing?.jobs ?? null;
  const total = metadataQuery.isPlaceholderData ? undefined : metadata?.total;
  const hasMore = listing?.has_more;
  const pageCount = total === undefined ? undefined : Math.ceil(total / JOBS_PER_PAGE);
  const firstId = jobs?.[0]?.id;

  useEffect(() => {
    if (browseQuery.isFetching || !listing || listing.jobs.length || !page) return;
    const lastPage = pageCount && pageCount <= page ? pageCount - 1 : 0;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Recover an empty page without probing earlier offsets.
    setPagination({ viewKey, index: lastPage });
  }, [browseQuery.isFetching, listing, page, pageCount, viewKey]);

  useEffect(() => {
    if (firstId && !selectedId && !window.matchMedia(MOBILE_WORKSPACE).matches) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Select the first result for the desktop split view after loading.
      setSelection({ viewKey, id: firstId });
    }
  }, [firstId, selectedId, viewKey]);

  const summaryLoaded = !!runSummary;
  const listingRevision = listing?.inbox_revision;
  const lastRevision = useRef<bigint | undefined>(undefined);
  useEffect(() => {
    if (inboxRevision === undefined) return;
    const revision = BigInt(inboxRevision);
    const advanced = lastRevision.current !== undefined && revision > lastRevision.current;
    // The first list and status can come from opposite sides of a worker commit.
    const staleListing = listingRevision !== undefined && BigInt(listingRevision) < revision;
    if (advanced || staleListing) refreshJobs(['job']);
    lastRevision.current = revision;
  }, [inboxRevision, listingRevision, refreshJobs]);

  const [error, setError] = useState('');
  const [notice, setNotice] = useState<{
    message: keyof typeof jobMessages;
    values?: MessageValues;
    jobId?: string;
    autoDismiss?: boolean;
    recoverFocus?: boolean;
    undo?:
      | { kind: 'decision'; id: string; version: string; eventId: number }
      | { kind: 'application'; id: string; eventId: number };
  } | null>(null);
  const clearNotice = useCallback(() => setNotice(null), []);

  const clearError = () => setError('');
  const refreshJob = (id: string) => refreshJobs(['job', id]);
  const {
    mutate: runAction,
    isPending: busy,
    variables: action,
  } = useMutation({
    mutationFn: ({
      perform,
    }: {
      target: string;
      jobAction?: JobAction;
      workspaceAction?: 'search' | 'first-search' | 'cancel' | 'undo' | 'dismiss-setup';
      perform: () => Promise<void>;
    }) => perform(),
    onMutate: () => {
      clearError();
      setNotice((current) => (current?.undo ? current : null));
    },
    onError: (error) => setError(error.message),
  });
  const pendingAction = busy ? action?.workspaceAction : undefined;

  const search = (source: 'search' | 'first-search') =>
    runAction({
      target: 'workspace',
      workspaceAction: source,
      perform: async () => {
        await startSearch(queryClient);
      },
    });

  const cancelRun = (id: string) =>
    runAction({
      target: 'workspace',
      workspaceAction: 'cancel',
      perform: () =>
        changeSearchRun(queryClient, id, 'cancel', () => {
          setNotice({ message: 'Run cancelled.' });
        }),
    });

  async function updateBrowseJobs(update: (jobs: JobRow[]) => JobRow[]) {
    await queryClient.cancelQueries({ queryKey: browseQueryKey, exact: true });
    queryClient.setQueryData<JobBrowse>(
      browseQueryKey,
      (current) => current && { ...current, jobs: update(current.jobs) },
    );
  }

  async function updateApplication(
    id: string,
    status: ApplicationStatus,
    eventId?: number | null,
    closedAtStage?: ApplicationStage | null,
  ) {
    const jobKey = ['job', id];
    await queryClient.cancelQueries({ queryKey: jobKey });
    const update = {
      status,
      ...(closedAtStage !== undefined && { closed_at_stage: closedAtStage }),
    };
    queryClient.setQueryData<JobDetail>(
      jobKey,
      (job) =>
        job && {
          ...job,
          ...update,
          ...(eventId !== undefined && { application_event_id: eventId }),
        },
    );
    const changesQueue = queue === 'applications' ? status === NOT_APPLIED : status !== NOT_APPLIED;
    await updateBrowseJobs((jobs) =>
      jobs.flatMap((job) => (job.id !== id ? [job] : changesQueue ? [] : [{ ...job, ...update }])),
    );
  }

  const review = (job: JobDetail, decision: ReviewDecision) =>
    runAction({
      target: job.id,
      jobAction: decision,
      perform: async () => {
        const jobKey = ['job', job.id];
        try {
          await send(`jobs/${job.id}/review`, 'POST', {
            decision,
            version: job.version,
          });
          const answered = decision !== 'accept';
          if (answered) {
            await queryClient.cancelQueries({ queryKey: jobKey });
            queryClient.setQueryData<JobDetail>(
              jobKey,
              (current) => current && { ...current, profile_question: null },
            );
          }
          setNotice({
            message: answered ? 'Profile updated' : 'Job kept',
            jobId: job.id,
            recoverFocus: answered,
          });
          if (answered) await queryClient.invalidateQueries({ queryKey: ['profile'] });
        } finally {
          refreshJobs(['run-latest']);
          await refreshQueries(queryClient, jobKey);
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
      jobAction: 'application',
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
          await updateApplication(job.id, status, event_id, closedAtStage);
          setNotice({
            jobId: job.id,
            message:
              status === SUBMITTED ? 'Application marked submitted' : 'Application status updated',
            recoverFocus,
            undo:
              event_id != null && status === SUBMITTED && job.status === NOT_APPLIED
                ? { kind: 'application', id: job.id, eventId: event_id }
                : undefined,
          });
        } finally {
          refreshJob(job.id);
        }
      },
    });

  const companyAction = (job: JobDetail, action: CompanyAction) =>
    runAction({
      target: job.id,
      jobAction: action,
      perform: async () => {
        if (action === 'watch') {
          const result = await send<
            { mode: 'board' } | { mode: 'discovery'; criteria: SearchPreferencesData }
          >(`jobs/${job.id}/watch-company`, 'POST', {});
          if (result.mode === 'discovery') {
            await queryClient.cancelQueries({ queryKey: ['criteria'] });
            queryClient.setQueryData(['criteria'], result.criteria);
          }
          void queryClient.invalidateQueries({ queryKey: ['companies'] });
          setNotice({
            jobId: job.id,
            message:
              result.mode === 'board'
                ? 'Watching {company}.'
                : 'Added {company} to preferred employers.',
            values: { company: job.company },
          });
          return;
        }
        const recoverFocus = document.activeElement?.matches(':focus-visible');
        await send('companies/block', 'PUT', { name: job.company, blocked: true });
        const hidesJobs = inInbox || queue === 'screened_out';
        if (hidesJobs) {
          const employer = job.company.trim().toLowerCase();
          const matches = (row: JobRow) => row.company.trim().toLowerCase() === employer;
          await updateBrowseJobs((jobs) => jobs.filter((row) => !matches(row)));
          setSelection((current) =>
            current?.viewKey === viewKey &&
            jobs?.some((row) => row.id === (current.cardId ?? current.id) && matches(row))
              ? null
              : current,
          );
        }
        refreshJobs(['companies']);
        setNotice({
          jobId: hidesJobs ? undefined : job.id,
          recoverFocus,
          message: 'Jobs from {company} are now hidden from the Job inbox and Screened out.',
          values: { company: job.company },
        });
      },
    });

  const decide = (
    action: 'skip' | 'restore',
    reason: string,
    id: string,
    version: string,
    expected_status: ApplicationStatus,
  ) =>
    runAction({
      target: id,
      jobAction: action,
      perform: async () => {
        const recoverFocus = document.activeElement?.matches(':focus-visible');
        try {
          const { decision_id } = await send<{ decision_id?: number }>(
            `jobs/${id}/${action}`,
            'POST',
            { version, reason, expected_status },
          );
          await updateBrowseJobs((jobs) => jobs.filter((job) => job.id !== id));
          refreshJobs(['job', id], ['screening-feedback']);
          setSelection((current) =>
            current?.viewKey === viewKey && current.id === id ? null : current,
          );
          setNotice({
            message: action === 'skip' ? 'Moved to Skipped.' : 'Restored to Job inbox.',
            recoverFocus,
            autoDismiss: action === 'skip',
            undo: decision_id ? { kind: 'decision', id, version, eventId: decision_id } : undefined,
          });
        } catch (error) {
          refreshJob(id);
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
      workspaceAction: 'undo',
      perform: async () => {
        try {
          if (undo.kind === 'decision') {
            await send(`jobs/${undo.id}/undo`, 'POST', {
              version: undo.version,
              decision_id: undo.eventId,
            });
          } else {
            const { event_id } = await send<{ event_id?: number | null }>(
              `jobs/${undo.id}/application`,
              'PATCH',
              {
                status: NOT_APPLIED,
                expected_status: SUBMITTED,
                expected_event_id: undo.eventId,
              },
            );
            await updateApplication(undo.id, NOT_APPLIED, event_id);
          }
          setNotice({
            message: undo.kind === 'decision' ? 'Decision undone.' : 'Application status restored.',
            jobId: undo.kind === 'application' ? undo.id : undefined,
            recoverFocus,
          });
        } finally {
          refreshJobs(['job', undo.id], ['screening-feedback']);
        }
      },
    });
  };

  const dismissFirstSearch = () =>
    runAction({
      target: 'workspace',
      workspaceAction: 'dismiss-setup',
      perform: async () => {
        await send('onboarding/dismiss', 'POST', {});
        await queryClient.invalidateQueries({ queryKey: ['run-latest'] });
      },
    });

  const visibleQueries = [browseQuery, metadataQuery, ...(runView ? [summaryQuery] : [])];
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

  function updateFilterUrl(href: string) {
    clearSelection();
    window.history.pushState(null, '', href);
  }

  const clearFiltersUrl = sort === 'newest' ? `${jobView.href}?sort=newest` : jobView.href;
  const clearFilters: LinkProps['onNavigate'] = (event) => {
    event.preventDefault();
    focusSearchAfterClear.current = true;
    updateFilterUrl(clearFiltersUrl);
  };

  function changePage(index: number) {
    clearSelection();
    setPagination({ viewKey, index });
    jobList.current?.scrollTo(0, 0);
    jobList.current?.scrollIntoView({ block: 'start' });
  }

  function changeFilter(
    name: JobFacetName | 'days' | 'q' | 'sort' | 'pay' | 'eligibility',
    values: string[],
  ) {
    const query = new URLSearchParams(window.location.search);
    query.delete(name);
    values.forEach((value) => query.append(name, value));
    updateFilterUrl(query.size ? `${jobView.href}?${query}` : jobView.href);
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
      label={t('Status')}
      optionLabel={(value) => text(jobStatusLabel(value))}
      options={metadata?.facets.status}
      optionsFailed={metadataQuery.isError}
      selected={filters.status}
      onChange={(values) => changeFilter('status', values)}
    />
  );
  const latest =
    runSummary?.latest_search === undefined ? runSummary?.latest : runSummary.latest_search;
  const activeSearch =
    runSummary?.search_running ?? (latest && ACTIVE_RUN_PHASES.includes(latest.phase));
  const activeInboxRunId = runSummary?.active_run_id;
  const emptyInbox = inInbox && !filtered && page === 0 && jobs?.length === 0;
  const onboarding = inInbox ? runSummary?.onboarding : undefined;
  const needsFirstSearch = onboarding && !onboarding.hidden && !onboarding.search_completed;
  const showFirstSearch = needsFirstSearch && jobs !== null;
  const firstSearchOwnsInbox = emptyInbox && showFirstSearch;
  const searchInEmptyInbox = emptyInbox && !firstSearchOwnsInbox;
  const checkingFirstSearch =
    inInbox && !filtered && (!summaryLoaded || (needsFirstSearch && jobs === null));
  const searchUnavailable = !!activeSearch || checkingFirstSearch;
  const activity = activeSearch
    ? t('Search in progress')
    : watching
      ? t('Updates in progress')
      : '';
  const searchFailed = latest?.phase === 'error';
  const incompleteEmptyInbox = searchInEmptyInbox && !activity && latest?.phase === 'partial';
  const emptyInboxTitle = activity
    ? t('No jobs to review yet')
    : emptyInbox && summaryQuery.isSuccess
      ? t('You’re all caught up')
      : t('No jobs to review');

  useLayoutEffect(() => {
    if (!restoreResultsFocus.current) return;
    restoreResultsFocus.current = false;
    if (firstId && document.activeElement === document.body) jobList.current?.focus();
  }, [firstId, searchInEmptyInbox]);

  const runSearchButton = (
    <button
      id="run-search"
      ref={searchInEmptyInbox ? trackEmptySearchFocus : undefined}
      className={filtered || jobs?.length ? 'quiet' : undefined}
      disabled={busy || searchUnavailable}
      data-unavailable={searchUnavailable || undefined}
      data-pending-action={busy || undefined}
      aria-busy={pendingAction === 'search' || undefined}
      onClick={() => search('search')}
    >
      {t('Run search')}
    </button>
  );
  const showFeedbackInDetails = !!notice?.jobId && notice.jobId === selectedId;
  const actionFeedback = notice && (
    <WorkspaceNotice
      key={notice.undo ? `${notice.undo.kind}:${notice.undo.eventId}` : notice.message}
      recoverFocus={notice.recoverFocus && !busy}
      reveal={!showFeedbackInDetails && !!notice.undo}
      autoDismiss={notice.autoDismiss}
      onExpire={clearNotice}
    >
      <FeedbackCheck />
      <span className="job-feedback-text">{t(notice.message, notice.values)}</span>
      {notice.undo && (
        <button
          className="quiet"
          disabled={busy}
          data-pending-action={busy || undefined}
          aria-busy={pendingAction === 'undo' || undefined}
          onClick={undo}
        >
          {t('Undo')}
        </button>
      )}
      <button className="icon-button" aria-label={t('Dismiss message')} onClick={clearNotice}>
        ×
      </button>
    </WorkspaceNotice>
  );
  return (
    <>
      <header className="app-toolbar">
        <div>
          <h1>{workspaceText(jobView.label)}</h1>
        </div>
        {inInbox && (
          <div className="search-toolbar-actions">
            {!firstSearchOwnsInbox && (
              <span className={activity ? 'search-activity' : 'sr-only'} role="status">
                {activity}
              </span>
            )}
            {!firstSearchOwnsInbox && !searchInEmptyInbox && runSearchButton}
            {activeInboxRunId && (
              <button
                type="button"
                className="quiet"
                disabled={busy}
                data-pending-action={busy || undefined}
                aria-busy={pendingAction === 'cancel' || undefined}
                onClick={() => cancelRun(activeInboxRunId)}
              >
                {t('Cancel run')}
              </button>
            )}
            {runSummary?.multiple_cancel_targets && (
              <Link className="quiet" href="/runs">
                {t('Choose a run to cancel')}
              </Link>
            )}
          </div>
        )}
      </header>
      {inInbox && <InboxFeedback />}
      {runView === 'review' && runSummary?.screening_billing_blocked && (
        <WorkspaceNotice isError>
          <span>
            {t('{provider} billing paused screening. Your queued jobs are saved.', {
              provider: runSummary.screening_billing_issue === 'jev_billing' ? 'Jev' : 'OpenAI',
            })}{' '}
            <Link href="/runs">{t('View Search runs')}</Link>{' '}
            {t('to resume after billing is restored.')}
          </span>
        </WorkspaceNotice>
      )}
      {error && action?.target === 'workspace' && (
        <div className="error" role="alert">
          <ApiErrorText message={error} />
        </div>
      )}
      {queryError && (
        <RetryAlert
          error={queryError}
          label={t('Refresh')}
          onRetry={() => {
            for (const query of visibleQueries) {
              if (query.error) void query.refetch({ cancelRefetch: false });
            }
          }}
        />
      )}
      {inInbox && !firstSearchOwnsInbox && (searchFailed || incompleteEmptyInbox) && (
        <WorkspaceNotice
          key={`${latest.created_at}:${latest.phase}`}
          autoDismiss={searchFailed}
          isError={searchFailed}
        >
          <span>
            {searchFailed
              ? t('Search failed.')
              : t('Some sources or openings couldn’t be checked.')}{' '}
            <Link href="/runs">{t('Search runs')}</Link>
          </span>
        </WorkspaceNotice>
      )}
      {showFirstSearch && (
        <FirstSearch
          status={onboarding}
          phase={latest?.phase}
          busy={busy}
          pendingAction={
            pendingAction === 'first-search' || pendingAction === 'dismiss-setup'
              ? pendingAction
              : undefined
          }
          onRun={() => search('first-search')}
          onDismiss={dismissFirstSearch}
        />
      )}

      {(!firstSearchOwnsInbox || notice) && (
        <>
          <div className="jobs-filters" role="group" aria-label={t('Filter jobs')}>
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
                aria-label={t('Search titles or companies')}
                placeholder={t('Title or company')}
                onChange={(event) => {
                  if (!event.target.value && q) changeFilter('q', []);
                }}
              />
              <button type="submit" aria-label={t('Search jobs')}>
                <WorkspaceIcon name="search" />
              </button>
            </form>
            {queue !== 'review' && statusFilter}
            <Popup className="more-filters">
              <summary
                aria-label={
                  menuFilterCount
                    ? t('Filters, {count} selected', { count: menuFilterCount })
                    : t('Filters')
                }
              >
                <WorkspaceIcon name="filters" /> {t('Filters')}
                {menuFilterCount > 0 && (
                  <span className="filter-count" aria-hidden="true">
                    {menuFilterCount}
                  </span>
                )}
              </summary>
              <div className="popup-panel filter-options">
                {queue === 'review' && statusFilter}
                <JobFacet
                  label={t('Title')}
                  options={metadata?.facets.title}
                  optionsFailed={metadataQuery.isError}
                  selected={filters.title}
                  searchable
                  onChange={(values) => changeFilter('title', values)}
                />
                <JobFacet
                  label={t('Location')}
                  options={metadata?.facets.place}
                  optionsFailed={metadataQuery.isError}
                  selected={filters.place}
                  searchable
                  onChange={(values) => changeFilter('place', values)}
                />
                <label className="filter-field">
                  {t('Work eligibility')}
                  <select
                    aria-label={t('Work eligibility')}
                    value={eligibility}
                    onChange={(e) =>
                      changeFilter('eligibility', e.target.value ? [e.target.value] : [])
                    }
                  >
                    <option value="">{t('Any eligibility')}</option>
                    <option value="eligible">{t('Eligible location')}</option>
                    <option value="unknown">{t('Unclear location')}</option>
                    <option value="excluded">{t('Location excluded')}</option>
                  </select>
                </label>
                <label className="filter-field">
                  {t('Pay disclosure')}
                  <select
                    aria-label={t('Pay disclosure')}
                    value={pay}
                    onChange={(e) => changeFilter('pay', e.target.value ? [e.target.value] : [])}
                  >
                    <option value="">{t('Any pay')}</option>
                    <option value="published">{t('Published pay')}</option>
                    <option value="undisclosed">{t('Undisclosed pay')}</option>
                  </select>
                </label>
                <label className="filter-field">
                  {t('Date')}
                  <select
                    aria-label={t('Date')}
                    value={days}
                    onChange={(event) =>
                      changeFilter(
                        'days',
                        event.currentTarget.value ? [event.currentTarget.value] : [],
                      )
                    }
                  >
                    <option value="">{t('Any date')}</option>
                    <option value="7">{t('Last 7 days')}</option>
                    <option value="30">{t('Last 30 days')}</option>
                  </select>
                </label>
              </div>
            </Popup>
            {filtered && (
              <Link
                className="clear-job-filters"
                href={clearFiltersUrl}
                onNavigate={clearFilters}
                prefetch={false}
              >
                {t('Clear filters')}
              </Link>
            )}
          </div>
          <div className="list-heading">
            <span>
              {total
                ? t(total === 1 ? '{count} role' : '{count} roles', { count: total })
                : listing || total === 0
                  ? t('Roles')
                  : t('Loading roles…')}
            </span>
            {inInbox && (
              <label>
                {t('Sort')}{' '}
                <select value={sort} onChange={(e) => changeFilter('sort', [e.target.value])}>
                  <option value="recommended">{t('Recommended')}</option>
                  <option value="newest">{t('Recent')}</option>
                </select>
              </label>
            )}
            {(queue === 'screened_out' || queue === 'skipped') && (
              <Link href="/feedback">{t('Screening feedback')}</Link>
            )}
          </div>
          <div
            className="workspace"
            data-application-view={applicationView || undefined}
            data-detail-open={activeSelection ? '' : undefined}
          >
            <section
              ref={jobList}
              className="jobs-list"
              aria-label={workspaceText(jobView.label)}
              tabIndex={-1}
            >
              {!!jobs?.length && (
                <div className="job-list-heading" aria-hidden="true">
                  <span>{t('Role')}</span>
                  <span>{applicationView ? t('Stage') : t('Location')}</span>
                  <span>{applicationView ? t('Activity') : t('Published pay')}</span>
                </div>
              )}
              {!showFeedbackInDetails && actionFeedback}
              {jobs === null ? (
                <p className="empty-inline" role="status">
                  {t('Loading jobs…')}
                </p>
              ) : jobs.length ? (
                jobs.map((job) => (
                  <JobCard
                    key={job.id}
                    job={job}
                    applicationView={applicationView}
                    selected={(activeSelection?.cardId ?? selectedId) === job.id}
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
                      ? t('No jobs match these filters')
                      : queue === 'review'
                        ? emptyInboxTitle
                        : queue === 'applications'
                          ? t('No applications yet')
                          : queue === 'screened_out'
                            ? t('No screened-out jobs')
                            : t('No jobs yet')}
                  </h2>
                  {filtered && (
                    <Link href={clearFiltersUrl} onNavigate={clearFilters} prefetch={false}>
                      {t('Clear filters')}
                    </Link>
                  )}
                  {searchInEmptyInbox && (
                    <>
                      {activity && (
                        <p role="status">
                          {t('New results will appear here as screening finishes.')}
                        </p>
                      )}
                      {runSearchButton}
                    </>
                  )}
                </div>
              )}
              {listing && (page > 0 || hasMore) && (
                <nav className="pagination" aria-label={t('Job pages')}>
                  <button
                    className="quiet"
                    disabled={page === 0}
                    onClick={() => changePage(page - 1)}
                  >
                    {t('Previous')}
                  </button>
                  <span aria-live="polite">
                    {t('Page {page}', { page: page + 1 })}
                    {pageCount !== undefined &&
                      (hasMore ? page + 1 < pageCount : page + 1 === pageCount) &&
                      ` ${t('of {count}', { count: pageCount })}`}
                  </span>
                  <button
                    className="quiet"
                    disabled={!hasMore}
                    onClick={() => changePage(page + 1)}
                  >
                    {t('Next')}
                  </button>
                </nav>
              )}
            </section>
            {activeSelection ? (
              <SelectedJob
                key={activeSelection.viewKey}
                id={activeSelection.id}
                title={jobs?.find((job) => job.id === activeSelection.id)?.title}
                applicationView={applicationView}
                inInbox={inInbox}
                busy={busy}
                pendingAction={
                  busy && action?.target === activeSelection.id ? action.jobAction : undefined
                }
                actionError={action?.target === activeSelection.id ? error : ''}
                onClose={closeDetails}
                onSelectPosting={(id) => {
                  clearError();
                  setSelection({
                    viewKey,
                    id,
                    cardId: activeSelection.cardId ?? activeSelection.id,
                  });
                }}
                actionFeedback={showFeedbackInDetails ? actionFeedback : null}
                onReview={review}
                onApplication={application}
                onDecide={decide}
                onCompanyAction={queue === 'screened_out' ? undefined : companyAction}
              />
            ) : jobs?.length ? (
              <aside className="job-detail" aria-label={t('Job details')}>
                <div className="job-detail-empty">
                  <h3>{t('Select a job')}</h3>
                </div>
              </aside>
            ) : null}
          </div>
        </>
      )}
    </>
  );
}
