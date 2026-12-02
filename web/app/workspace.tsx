'use client';

import { useSearchParams } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, displayDate, send } from './api-client';
import { STATUSES, type Criteria, type JobBrowse, type JobDetail, type JobFacetName, type Run, type RunSummary } from './types';
import { JobCard, JobFacet, SelectedJob, RunProgress, ScreeningFeedback } from './jobs-workflow';
import { CriteriaEditor } from './criteria-workflow';
import { ProfileEditor } from './profile-workflow';
import RankingHistory from './ranking-history';
import { WorkspaceLink } from './workspace-link';
import { JOB_VIEWS, WorkspaceSidebar } from './workspace-sidebar';
import { SearchSchedule } from './search-schedule';
import { OnboardingChecklist } from './onboarding-checklist';
import { CompanySettings } from './company-settings';

const SETUP = { profile: 'Profile', criteria: 'Search preferences', schedule: 'Schedule' } as const;
const JOBS_PER_PAGE = 10;
const POLL_INTERVAL = 3500;
const ACTIVE_PHASES = ['queued', 'collecting', 'screening'];
const terms = (values: string[]) => values.map((value) => value.trim()).filter(Boolean);

export default function Workspace({ signOutAction }: { signOutAction?: () => Promise<void> }) {
  const searchParams = useSearchParams();
  const requestedView = searchParams.get('view');
  const view = requestedView === 'companies' || (requestedView === 'profile' && searchParams.get('step') === 'preferences') ? 'criteria' : requestedView;
  const setup = view !== null && Object.hasOwn(SETUP, view);
  const guidedSetup = searchParams.get('onboarding') === '1';
  const section = view === 'activity' || view === 'runs' ? 'runs'
    : setup || view === 'feedback' || view === 'baseline' ? view : 'jobs';
  const requestedDays = searchParams.get('days');
  const days = requestedDays === '7' || requestedDays === '30' ? requestedDays : '';
  const filters = {
    title: searchParams.getAll('title'), place: searchParams.getAll('place'),
    status: searchParams.getAll('status').filter((value) => STATUSES.includes(value) || ['Needs review', 'Ready to review', 'Restored', 'Screened out', 'Deferred'].includes(value)),
  };
  const jobView = JOB_VIEWS.find(({ id }) => id === searchParams.get('queue')) ?? JOB_VIEWS[0];
  const queue = jobView.id;
  const title = setup ? SETUP[section as keyof typeof SETUP] : section === 'runs' ? 'Search runs' :
    section === 'feedback' ? 'Screening feedback' : section === 'baseline' ? 'Ranking history' : jobView.label;
  const q = searchParams.get('q') || '';
  const sort = searchParams.get('sort') === 'newest' ? 'newest' : 'recommended';
  const requestedPay = searchParams.get('pay');
  const pay = requestedPay === 'published' || requestedPay === 'undisclosed' ? requestedPay : '';
  const eligibility = searchParams.get('eligibility') || '';
  const query = new URLSearchParams({ queue, sort });
  if (eligibility) query.set('eligibility', eligibility);
  if (q) query.set('q', q);
  if (pay) query.set('pay', pay);
  if (days) query.set('days', days);
  for (const [name, values] of Object.entries(filters)) {
    values.forEach((value) => query.append(name, value));
  }
  const jobsQuery = query.toString();
  const viewKey = `${section}:${jobsQuery}`;
  const [pagination, setPagination] = useState({ viewKey, index: 0 });
  const page = pagination.viewKey === viewKey ? pagination.index : 0;
  const [selection, setSelection] = useState<{ viewKey: string; id: string; prefetched?: boolean } | null>(null);
  const activeSelection = selection?.viewKey === viewKey ? selection : null;
  const selectedId = activeSelection?.id;
  const jobList = useRef<HTMLElement>(null);
  const [visitedProfile, setVisitedProfile] = useState(section === 'profile');
  useEffect(() => { if (section === 'profile') setVisitedProfile(true); }, [section]);

  const queryClient = useQueryClient();
  const runView = section === 'runs' ? 'history'
    : section === 'jobs' && (queue === 'review' || queue === 'screened_out') ? queue : null;
  const historyQuery = useQuery({
    queryKey: ['runs'],
    queryFn: ({ signal }) => api<Run[]>('runs', { signal }),
    enabled: runView === 'history',
    subscribed: runView === 'history',
    refetchInterval: (query) => runView !== 'history' ? false
      : query.state.data?.some(run => ACTIVE_PHASES.includes(run.phase) || run.pending_assessments > 0) ? POLL_INTERVAL : 30_000,
  });
  const runs = historyQuery.data;
  const summaryQuery = useQuery({
    queryKey: runView === 'review' ? ['run-latest', 'onboarding'] : ['run-latest'],
    queryFn: ({ signal }) => api<RunSummary>(runView === 'review' ? 'runs/latest?include_onboarding=true' : 'runs/latest', { signal }),
    enabled: runView === 'review' || runView === 'screened_out',
    subscribed: runView === 'review' || runView === 'screened_out',
    refetchInterval: (query) => query.state.data?.watching ? POLL_INTERVAL : false,
  });
  const runSummary = summaryQuery.data;
  const watching = (runView === 'review' || runView === 'screened_out') && !!runSummary?.watching;
  const browseQuery = useQuery({
    queryKey: ['jobs', jobsQuery, page],
    enabled: section === 'jobs',
    subscribed: section === 'jobs',
    queryFn: async ({ queryKey, signal }) => {
      const firstLoad = !queryClient.getQueryData(queryKey);
      const prefetch = firstLoad && window.matchMedia('(min-width: 761px)').matches;
      const url = `jobs/browse?${jobsQuery}&limit=${JOBS_PER_PAGE}&offset=${page * JOBS_PER_PAGE}`;
      const result = await api<JobBrowse>(prefetch ? `${url}&include_first_detail=true` : url, { signal });
      signal.throwIfAborted();
      const first = result.first_detail;
      if (prefetch && first && first.id === result.jobs[0]?.id) {
        queryClient.setQueryData<JobDetail>(['job', first.id], current => current ?? first);
      }
      return result;
    },
    refetchInterval: watching ? POLL_INTERVAL : false,
  });
  const listing = browseQuery.data;
  const jobs = listing?.jobs ?? null;
  const pageCount = listing ? Math.ceil(listing.total / JOBS_PER_PAGE) : 0;
  const firstId = jobs?.[0]?.id;
  const hasFirstDetail = !!firstId && listing?.first_detail?.id === firstId;

  useEffect(() => {
    if (!listing) return;
    const lastPage = Math.max(0, pageCount - 1);
    if (page > lastPage) setPagination({ viewKey, index: lastPage });
  }, [listing, page, pageCount, viewKey]);

  useEffect(() => {
    if (section === 'jobs' && firstId && !selectedId && window.matchMedia('(min-width: 761px)').matches) {
      setSelection({ viewKey, id: firstId, prefetched: hasFirstDetail });
    }
  }, [firstId, hasFirstDetail, section, selectedId, viewKey]);

  const lastWatch = useRef({ runView, watching });
  useEffect(() => {
    // The summary can finish before the list and detail observers see the final results.
    if (lastWatch.current.runView === runView && lastWatch.current.watching && !watching) {
      void queryClient.invalidateQueries({ queryKey: ['jobs'] });
      void queryClient.invalidateQueries({ queryKey: ['job'] });
    }
    lastWatch.current = { runView, watching };
  }, [queryClient, runView, watching]);

  const criteriaQuery = useQuery({
    queryKey: ['criteria'],
    queryFn: ({ signal }) => api<Criteria>('criteria', { signal }),
    enabled: section === 'criteria',
    subscribed: section === 'criteria',
  });
  const [criteriaDraft, setCriteriaDraft] = useState<Criteria | null>(null);
  const criteria = criteriaDraft ?? criteriaQuery.data ?? null;

  useEffect(() => {
    if (section === 'criteria' && requestedView === 'companies') {
      document.getElementById('companies')?.scrollIntoView();
    }
  }, [section, requestedView, criteria]);

  const [error, setError] = useState('');
  const [notice, setNotice] = useState<{ text: string; undo?: { id: string; version: string; decision_id: number } } | null>(null);
  const clearError = () => setError('');
  const showError = (reason: Error) => setError(reason.message);
  const invalidate = (...keys: string[][]) => Promise.all(keys.map(queryKey => queryClient.invalidateQueries({ queryKey })));
  const refreshJob = (id: string) => invalidate(['job', id], ['jobs']);
  const mutationOptions = { onMutate: clearError, onError: showError };

  const search = useMutation({
    ...mutationOptions,
    mutationFn: () => send('runs', 'POST', { kind: 'search' }),
    onSuccess: async () => {
      setNotice({ text: 'Search queued' });
      await invalidate(['runs'], ['run-latest'], ['jobs']);
    },
  });
  const keep = useMutation({
    ...mutationOptions,
    mutationFn: (job: JobDetail) => send(`jobs/${job.id}/review`, 'POST', { decision: 'accept', version: job.version, note: '' }),
    onSuccess: async (_, job) => {
      setNotice({ text: 'Job kept' });
      await invalidate(['job', job.id], ['jobs'], ['run-latest']);
    },
  });
  const application = useMutation({
    ...mutationOptions,
    mutationFn: ({ job, status }: { job: JobDetail; status: string }) =>
      send(`jobs/${job.id}/application`, 'PUT', { status, expected_status: job.status }),
    onSuccess: (_, { status }) => {
      setNotice({ text: status === 'Submitted' ? 'Application marked submitted' : 'Application status updated' });
    },
    onSettled: (_, __, { job }) => refreshJob(job.id),
  });
  const decision = useMutation({
    ...mutationOptions,
    mutationFn: ({ action, reason, id, version, expected_status }: {
      action: 'skip' | 'restore'; reason: string; id: string; version: string; expected_status?: string;
    }) => send<{ decision_id?: number }>(`jobs/${id}/${action}`, 'POST', { version, reason, expected_status }),
    onError: async (reason, { id }) => {
      await refreshJob(id);
      showError(reason);
    },
    onSuccess: async ({ decision_id }, { action, id, version }) => {
      setNotice({ text: action === 'skip' ? 'Moved to Skipped.' : 'Restored to Job inbox.',
        undo: decision_id ? { id, version, decision_id } : undefined });
      await invalidate(['jobs'], ['job', id], ['screening-feedback'], ['ranking-history']);
      setSelection(current => current?.viewKey === viewKey && current.id === id ? null : current);
    },
  });
  const undo = useMutation({
    ...mutationOptions,
    mutationFn: ({ id, version, decision_id }: NonNullable<NonNullable<typeof notice>['undo']>) =>
      send(`jobs/${id}/undo`, 'POST', { version, decision_id }),
    onSuccess: async (_, { id }) => {
      setNotice({ text: 'Decision undone.' });
      await invalidate(['job', id], ['jobs'], ['screening-feedback'], ['ranking-history']);
    },
  });
  const saveCriteria = useMutation({
    ...mutationOptions,
    mutationFn: (draft: Criteria) => send<Criteria>('criteria', 'PUT', {
      ...draft, titles: terms(draft.titles), skills: terms(draft.skills), avoid: terms(draft.avoid),
    }),
    onSuccess: async (saved) => {
      await queryClient.cancelQueries({ queryKey: ['criteria'] });
      queryClient.setQueryData(['criteria'], saved);
      setCriteriaDraft(null);
      setNotice({ text: 'Search preferences saved.' });
      await invalidate(['jobs'], ['runs'], ['run-latest']);
      const currentView = new URLSearchParams(window.location.search);
      if (guidedSetup && ['profile', 'criteria'].includes(currentView.get('view') ?? '') && currentView.get('onboarding') === '1') {
        window.history.pushState(null, '', '/');
      }
    },
  });
  const dismissChecklist = useMutation({
    ...mutationOptions,
    mutationFn: () => send('onboarding/dismiss', 'POST', {}),
    onSuccess: () => invalidate(['run-latest']),
  });
  const busy = search.isPending || keep.isPending || application.isPending || decision.isPending
    || undo.isPending || saveCriteria.isPending || dismissChecklist.isPending;
  const visibleQueries = section === 'runs' ? [historyQuery]
    : section === 'jobs' ? [browseQuery, ...(runView ? [summaryQuery] : [])]
    : section === 'criteria' ? [criteriaQuery] : [];
  const queryError = visibleQueries.find(query => query.error)?.error?.message;

  function clearSelection() {
    clearError();
    setSelection(null);
  }

  function changePage(index: number) {
    clearSelection();
    setPagination({ viewKey, index });
    jobList.current?.scrollIntoView({ block: 'start' });
  }

  function changeFilter(name: JobFacetName | 'days' | 'q' | 'sort' | 'pay' | 'eligibility', values: string[]) {
    const query = new URLSearchParams(window.location.search);
    query.set('queue', queue);
    query.delete(name);
    values.forEach((value) => query.append(name, value));
    clearSelection();
    window.history.pushState(null, '', `/?${query}`);
  }

  const otherFilters = filters.title.length + filters.place.length + Number(!!pay) + Number(!!eligibility) + Number(!!days);
  const filtered = !!(otherFilters || filters.status.length || q);
  const latest = runSummary?.latest_search === undefined ? runSummary?.latest : runSummary.latest_search;
  const activeSearch = section === 'runs'
    ? runs?.some(run => (run.kind === 'search' || run.kind === 'demo') && ACTIVE_PHASES.includes(run.phase))
    : latest && ACTIVE_PHASES.includes(latest.phase);
  const onboarding = runView === 'review' ? runSummary?.onboarding : undefined;
  const showChecklist = onboarding && !onboarding.hidden && jobs !== null;
  const checklistOwnsSearch = showChecklist && jobs?.length === 0 && !filtered && !onboarding.search_completed;
  const firstRunEmpty = showChecklist && jobs?.length === 0 && !filtered && !latest;
  const monitorLabel = !runSummary ? 'Search runs' : !latest ? 'No searches yet' : latest.phase === 'error' ? 'Search failed' :
    activeSearch ? 'Search in progress' : latest.phase === 'partial' ? 'Partial results' :
    watching ? 'Updates in progress' : 'Up to date';
  const monitorWarning = latest && (latest.phase === 'partial' || latest.phase === 'error');
  return <div className="app-shell">
    <a className="skip-link" href="#main-content">Skip to content</a>
    <WorkspaceSidebar section={section} queue={queue} setup={setup} totals={listing?.totals}
      onNavigate={clearSelection} signOutAction={signOutAction} />
    <main id="main-content" className="app-main" tabIndex={-1}>
    <header className="app-toolbar"><div><h1>{title}</h1></div>
      {((section === 'jobs' && queue === 'review') || section === 'runs') && <div className="top">
        {section === 'jobs' && <WorkspaceLink className={`monitor ${monitorWarning ? 'warning' : ''}`} href="/?view=runs" aria-label="Search runs">
          <strong>{monitorLabel}</strong>{latest && <small>{displayDate(latest.finished_at || latest.created_at)}</small>}</WorkspaceLink>}
        {!checklistOwnsSearch && <button id="run-search" disabled={busy || !!activeSearch} onClick={() => search.mutate()}>Run search</button>}
      </div>}
    </header>
    {setup && <nav className="setup-tabs" aria-label="Settings">{Object.entries(SETUP).map(([id, label]) =>
      <WorkspaceLink key={id} href={`/?view=${id}`} onNavigate={clearSelection} aria-current={section === id ? 'page' : undefined}>{label}</WorkspaceLink>)}</nav>}

    {(error || queryError) && <div className="error" role="alert"><span>{error || queryError}</span>
      <button className="quiet" onClick={() => {
        clearError();
        for (const query of visibleQueries) {
          if (error || query.error) void query.refetch({ cancelRefetch: false });
        }
      }}>Retry</button></div>}
    {notice && <div className="notice" role="status">{notice.text}{notice.undo && <button className="quiet" disabled={busy} onClick={() => notice.undo && undo.mutate(notice.undo)}>Undo</button>}<button className="icon" aria-label="Dismiss message" onClick={() => setNotice(null)}>×</button></div>}

    {showChecklist && <OnboardingChecklist status={onboarding} busy={busy} searching={!!activeSearch} onRun={() => search.mutate()}
      onDismiss={() => dismissChecklist.mutate()} />}

    {section === 'jobs' && !firstRunEmpty && <>
      <div className="jobs-filters" role="group" aria-label="Filter jobs">
        <form key={queue+q} role="search" onSubmit={event => {
          event.preventDefault();
          const term = String(new FormData(event.currentTarget).get('q') || '').trim();
          changeFilter('q', term ? [term] : []);
        }}><input type="search" name="q" defaultValue={q} aria-label="Search titles or companies" placeholder="Search titles or companies" onChange={event=>{
          if (!event.target.value && q) changeFilter('q', []);
        }}/><button type="submit" aria-label="Search jobs">⌕</button></form>
        <JobFacet label="Status" options={listing?.facets.status ?? []} selected={filters.status} onChange={(values) => changeFilter('status', values)} />
        <details className="more-filters"><summary>Filters{otherFilters ? ` (${otherFilters})` : ''}</summary><div className="filter-options">
        <JobFacet label="Title" options={listing?.facets.title ?? []} selected={filters.title} searchable onChange={(values) => changeFilter('title', values)} />
        <JobFacet label="Location" options={listing?.facets.place ?? []} selected={filters.place} searchable onChange={(values) => changeFilter('place', values)} />
        <select aria-label="Work eligibility" value={eligibility} onChange={e => changeFilter('eligibility', e.target.value ? [e.target.value] : [])}>
          <option value="">Any eligibility</option><option value="eligible">Eligible location</option><option value="unknown">Unclear location</option><option value="excluded">Location excluded</option>
        </select>
        <select className="date-filter" aria-label="Pay disclosure" value={pay} onChange={e=>changeFilter('pay', e.target.value ? [e.target.value] : [])}>
          <option value="">Any pay</option><option value="published">Published pay</option><option value="undisclosed">Undisclosed pay</option>
        </select>
        <select className="date-filter" aria-label="Date" value={days}
          onChange={(event) => changeFilter('days', event.currentTarget.value ? [event.currentTarget.value] : [])}>
          <option value="">Any date</option>
          <option value="7">Last 7 days</option>
          <option value="30">Last 30 days</option>
        </select>
        </div></details>
        {filtered && <WorkspaceLink href={`/?queue=${queue}`} onNavigate={clearSelection}>Clear filters</WorkspaceLink>}
      </div>
      <div className="list-heading"><span>{listing ? `${listing.total} roles` : 'Loading roles…'}</span>
        {queue === 'review' && <div><label>Sort by <select value={sort} onChange={e=>changeFilter('sort', [e.target.value])}>
          <option value="recommended">Recommended</option><option value="newest">Newest posting</option></select></label></div>}
        {(queue === 'screened_out' || queue === 'skipped') && <WorkspaceLink href="/?view=feedback">Screening feedback</WorkspaceLink>}
      </div>
      {queue === 'review' && jobs && jobs.length > 0 && <p className="inbox-guidance">Open a role to review the evidence behind its assessment.</p>}
      <div className="workspace">
        <section ref={jobList} className="jobs-list" aria-label={jobView.label}>
          {jobs === null ? <p className="empty-inline" role="status">Loading jobs…</p> :
            jobs.length ? jobs.map((job) => <JobCard key={job.id} job={job} selected={selectedId === job.id} onOpen={() => { clearError(); setSelection({ viewKey, id: job.id }); }} />) :
            <div className="empty"><h2>{filtered ? 'No jobs match these filters' :
              queue === 'review' ? 'No jobs to review' : queue === 'applications' ? 'No applications yet' :
                queue === 'screened_out' ? 'No screened-out jobs' : 'No jobs yet'}</h2>
              {filtered ? <WorkspaceLink href={`/?queue=${queue}`} onNavigate={clearSelection}>Clear filters</WorkspaceLink> :
                queue === 'review' && runSummary && <p role="status">{latest?.phase === 'error'
                  ? 'The latest search failed. Run search again or open Search runs for details.'
                  : watching ? 'New results will appear here as screening finishes.'
                  : latest?.phase === 'partial' ? 'The latest search was incomplete. See Search runs for details.'
                  : latest?.phase === 'ready' ? 'The latest search finished with no roles to review.'
                  : 'Select Run search to check for new openings.'}</p>}
            </div>}
          {pageCount > 1 && <nav className="pagination" aria-label="Job pages">
            <button className="quiet" disabled={page === 0} onClick={() => changePage(page - 1)}>Previous</button>
            <span aria-live="polite">Page {page + 1} of {pageCount}</span>
            <button className="quiet" disabled={page + 1 >= pageCount} onClick={() => changePage(page + 1)}>Next</button>
          </nav>}
        </section>
        {activeSelection ? <SelectedJob key={activeSelection.id} id={activeSelection.id} prefetched={activeSelection.prefetched}
          pollInterval={watching ? POLL_INTERVAL : false} busy={busy} onClose={clearSelection}
          onKeep={job => keep.mutate(job)}
          onApplication={(job, status) => application.mutate({ job, status })}
          onDecide={(action, reason, id, version, expected_status) =>
            decision.mutate({ action, reason, id, version, expected_status })} /> :
          <aside className="jobdetail" aria-label="Job details"><div className="asideempty"><h3>Select a job</h3></div></aside>}
      </div>
    </>}

    {section === 'baseline' && <RankingHistory />}
    {(visitedProfile || section === 'profile') && <div id="experience" hidden={section !== 'profile'}>
      <ProfileEditor guidedSetup={guidedSetup} active={section === 'profile'} />
    </div>}
    {section === 'criteria' && <>
      <CriteriaEditor criteria={criteria} busy={busy} onSave={event => {
        event.preventDefault();
        if (criteria) saveCriteria.mutate(criteria);
      }} onChange={update => setCriteriaDraft(draft => typeof update === 'function' ? update(draft ?? criteriaQuery.data ?? null) : update)}
        continueOnSave={guidedSetup} />
      <div id="companies"><CompanySettings /></div>
    </>}
    {section === 'schedule' && <>
      <SearchSchedule />
      <WorkspaceLink href="/?view=runs">View search runs</WorkspaceLink>
    </>}
    {section === 'feedback' && <ScreeningFeedback />}
    {section === 'runs' && <section className="runs-page">
      <div className="run-history-heading"><h2>Recent runs</h2><WorkspaceLink href="/?view=schedule">Manage schedule</WorkspaceLink></div>
      {historyQuery.isPending && !queryError && <p>Loading search runs…</p>}
      {runs?.length === 0 && <p>No searches yet.</p>}
      {runs?.map((run, i) => <RunProgress key={run.id} run={run} earlierPending={i === 0 ? runs.slice(1).reduce((n,r)=>n+r.pending_assessments,0) : 0}/>)}
    </section>}
    </main>
  </div>;
}
