'use client';

import { useT, useTranslateText } from './locale-provider';
import { jobMessages } from '../lib/job-messages';
import { workspaceMessages } from '../lib/workspace-messages';

import {
  useContext,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, invalidateJobLists, jobMetadataQuery, refreshQueries } from '../lib/api-client';
import { WorkspaceIcon } from './workspace-icon';
import { Popup } from './popup';
import { WorkspaceSelect } from './workspace-select';
import { InboxFeedback } from './product-feedback';
import type { JobBrowse, JobFacetName, ScreenOuts } from '../lib/types';
import { jobsPerPageKey } from '../lib/browser-preferences';
import { jobStatusLabel } from '../lib/job-status';
import { matchingBusy, MatchingStatusContext } from '../lib/matching';
import { JobCard } from './job-card';
import { JobFacet } from './job-facet';
import { placeFilterLabel } from '../lib/work-location';
import { SelectedJob } from './selected-job';
import Link, { type LinkProps } from 'next/link';
import { ErrorAlert, FeedbackCheck, RetryAlert } from './workflow-feedback';
import { JOB_VIEWS, MOBILE_WORKSPACE } from './workspace-sidebar';
import { FirstSearch } from './first-search';
import { NoMatches } from './no-matches';
import { MatchingStatus } from './matching-status';
import {
  selectedCardId,
  useJobActions,
  useJobFilters,
  type JobSelection,
} from './use-job-workspace';

const PAGE_SIZES = ['10', '25', '50'] as const;
type PageSize = (typeof PAGE_SIZES)[number];

function savedPageSize(): PageSize {
  try {
    const saved = localStorage.getItem(jobsPerPageKey);
    return PAGE_SIZES.find((size) => size === saved) ?? PAGE_SIZES[0];
  } catch {
    return PAGE_SIZES[0];
  }
}

// Only this list changes the size, and changing it renders the list again.
const watchNothing = () => () => {};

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
  const { searchParams, filters, q, sort, pay, days, eligibility, filtersQuery, jobsQuery } =
    useJobFilters(queue);
  const pageSize = useSyncExternalStore(watchNothing, savedPageSize, () => PAGE_SIZES[0]);
  const jobsPerPage = Number(pageSize);
  const viewKey = `jobs:${jobsQuery}`;
  const [pagination, setPagination] = useState({ viewKey, index: 0 });
  const page = pagination.viewKey === viewKey ? pagination.index : 0;
  const [selection, setSelection] = useState<JobSelection>(null);
  const activeSelection = selection?.viewKey === viewKey ? selection : null;
  const selectedId = activeSelection?.id;
  const cardId = selectedCardId(activeSelection);
  const jobList = useRef<HTMLElement>(null);
  const searchField = useRef<HTMLInputElement>(null);
  const focusSearchAfterClear = useRef(false);

  useEffect(() => {
    if (!focusSearchAfterClear.current) return;
    focusSearchAfterClear.current = false;
    searchField.current?.focus();
  }, [searchParams]);

  // The inbox and Screened out change as matching finishes, so they follow its revision.
  const followsMatching = queue === 'review' || queue === 'screened_out';
  const statusQuery = useContext(MatchingStatusContext);
  const matching = followsMatching ? statusQuery?.data : undefined;
  const inboxRevision = matching?.inbox_revision;
  const queryClient = useQueryClient();
  const browseQueryKey = ['jobs', 'browse', jobsQuery, pageSize, String(page)];
  const browseQuery = useQuery(
    apiQuery<JobBrowse>(
      `jobs/browse?${jobsQuery}&limit=${jobsPerPage}&offset=${page * jobsPerPage}`,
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
  const pageCount = total === undefined ? undefined : Math.ceil(total / jobsPerPage);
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

  const {
    action,
    application,
    busy,
    clearError,
    clearNotice,
    companyAction,
    decide,
    dismissFirstSearch,
    error,
    notice,
    pendingAction,
    review,
    undo,
  } = useJobActions({ queue, viewKey, browseQueryKey, activeSelection, setSelection });
  const listingRevision = listing?.inbox_revision;
  const lastRevision = useRef<bigint | undefined>(undefined);
  useEffect(() => {
    if (inboxRevision === undefined) return;
    const revision = BigInt(inboxRevision);
    const advanced = lastRevision.current !== undefined && revision > lastRevision.current;
    // The first list and status can come from opposite sides of a worker commit.
    const staleListing = listingRevision !== undefined && BigInt(listingRevision) < revision;
    if (advanced || staleListing) {
      void invalidateJobLists(queryClient);
      void refreshQueries(queryClient, ['job']);
    }
    lastRevision.current = revision;
  }, [inboxRevision, listingRevision, queryClient]);

  function selectJob(id: string | null, groupId?: string) {
    clearError();
    setSelection(id ? { viewKey, id, cardId: groupId } : null);
  }

  function closeDetails() {
    const card = jobList.current?.querySelector<HTMLButtonElement>('button[aria-pressed="true"]');
    const focused = document.activeElement;
    selectJob(null);
    // A background refresh can close the details while the person types in search.
    if (focused && focused !== document.body && !focused.closest('.job-detail')) return;
    // The card becomes focusable after the phone layout shows the queue again.
    requestAnimationFrame(() => (card ?? jobList.current)?.focus());
  }

  function retireMissingSelection() {
    if (!activeSelection || !browseQuery.isSuccess || browseQuery.isFetching) return;
    if (
      inboxRevision !== undefined &&
      BigInt(browseQuery.data.inbox_revision) < BigInt(inboxRevision)
    )
      return;
    if (!browseQuery.data.jobs.some((job) => job.id === cardId)) {
      closeDetails();
    } else if (cardId && cardId !== activeSelection.id) {
      // The group still has a card. Only the alternate we were viewing is gone.
      selectJob(cardId);
    }
  }

  function updateFilterUrl(href: string) {
    selectJob(null);
    window.history.pushState(null, '', href);
  }

  const clearFiltersUrl = sort === 'newest' ? `${jobView.href}?sort=newest` : jobView.href;
  const clearFilters: LinkProps['onNavigate'] = (event) => {
    event.preventDefault();
    focusSearchAfterClear.current = true;
    updateFilterUrl(clearFiltersUrl);
  };

  function changePage(index: number) {
    selectJob(null);
    setPagination({ viewKey, index });
    jobList.current?.scrollTo(0, 0);
    jobList.current?.scrollIntoView({ block: 'start' });
  }

  function changePageSize(size: PageSize) {
    try {
      localStorage.setItem(jobsPerPageKey, size);
    } catch {
      return; // Without storage the list keeps its default length.
    }
    changePage(0); // Its render reads the saved size.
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
  const emptyInbox = inInbox && !filtered && page === 0 && jobs?.length === 0;
  const onboarding = inInbox ? matching?.onboarding : undefined;
  const showFirstSearch =
    onboarding && !onboarding.hidden && !onboarding.search_completed && jobs !== null;
  const firstSearchOwnsInbox = emptyInbox && showFirstSearch;
  const matchingNow = !!matching && matchingBusy(matching);
  // An inbox that never had a match explains why, once a pass has finished. Advice from an earlier pass is never shown
  // while matching runs again.
  const explainEmpty =
    emptyInbox && !firstSearchOwnsInbox && !matchingNow && !!matching?.latest_pass?.finished_at;
  const screenOutsQuery = useQuery({
    ...apiQuery<ScreenOuts>('matching/screen-outs', ['matching', 'screen-outs']),
    enabled: explainEmpty,
  });
  const visibleQueries = [
    browseQuery,
    metadataQuery,
    ...(followsMatching && statusQuery ? [statusQuery] : []),
    ...(explainEmpty ? [screenOutsQuery] : []),
  ];
  const queryError = visibleQueries.find((query) => query.error)?.error?.message;
  const noMatches =
    explainEmpty &&
    screenOutsQuery.data &&
    !screenOutsQuery.data.ever_matched &&
    screenOutsQuery.data.checked
      ? screenOutsQuery.data
      : undefined;
  const emptyInboxTitle = matchingNow
    ? t('No jobs to review yet')
    : emptyInbox && statusQuery?.isSuccess
      ? t('You’re all caught up')
      : t('No jobs to review');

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
        {inInbox && matching && !firstSearchOwnsInbox && <MatchingStatus status={matching} />}
      </header>
      {inInbox && <InboxFeedback />}
      {error && action?.target === 'workspace' && <ErrorAlert message={error} />}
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
      {showFirstSearch && matching && (
        <FirstSearch
          status={matching}
          busy={busy}
          dismissing={pendingAction === 'dismiss-setup'}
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
                  optionLabel={(value) => placeFilterLabel(value, t)}
                  options={metadata?.facets.place}
                  optionsFailed={metadataQuery.isError}
                  selected={filters.place}
                  searchable
                  onChange={(values) => changeFilter('place', values)}
                />
                <WorkspaceSelect
                  className="filter-field"
                  label={t('Work eligibility')}
                  value={eligibility}
                  onChange={(value) => changeFilter('eligibility', value ? [value] : [])}
                  options={[
                    { value: '', label: t('Any eligibility') },
                    { value: 'eligible', label: t('Eligible location') },
                    { value: 'unknown', label: t('Unclear location') },
                    { value: 'excluded', label: t('Location excluded') },
                  ]}
                />
                <WorkspaceSelect
                  className="filter-field"
                  label={t('Pay disclosure')}
                  value={pay}
                  onChange={(value) => changeFilter('pay', value ? [value] : [])}
                  options={[
                    { value: '', label: t('Any pay') },
                    { value: 'published', label: t('Published pay') },
                    { value: 'undisclosed', label: t('Undisclosed pay') },
                  ]}
                />
                <WorkspaceSelect
                  className="filter-field"
                  label={t('Date')}
                  value={days}
                  onChange={(value) => changeFilter('days', value ? [value] : [])}
                  options={[
                    { value: '', label: t('Any date') },
                    { value: '7', label: t('Last 7 days') },
                    { value: '30', label: t('Last 30 days') },
                  ]}
                />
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
              <WorkspaceSelect
                label={t('Sort')}
                value={sort}
                onChange={(value) => changeFilter('sort', [value])}
                options={[
                  { value: 'recommended', label: t('Recommended') },
                  { value: 'newest', label: t('Recent') },
                ]}
              />
            )}
            {(metadata?.total ?? 0) > Number(PAGE_SIZES[0]) && (
              <WorkspaceSelect
                label={t('Per page')}
                value={pageSize}
                onChange={changePageSize}
                options={PAGE_SIZES.map((size) => ({ value: size, label: size }))}
              />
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
                  {!applicationView && <span>{t('Posted')}</span>}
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
                    selected={cardId === job.id}
                    onOpen={() => selectJob(job.id)}
                  />
                ))
              ) : noMatches ? (
                <NoMatches screenOuts={noMatches} />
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
                  {emptyInbox && !firstSearchOwnsInbox && matchingNow && (
                    <p role="status">{t('New results will appear here as screening finishes.')}</p>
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
                onMissing={retireMissingSelection}
                onSelectPosting={(id) => selectJob(id, cardId)}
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
