'use client';

import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { ComponentProps, FormEvent } from 'react';
import { api, displayDate, send } from './api-client';
import { STATUSES, type Criteria, type JobBrowse, type JobDetail, type JobFacetName, type Run, type RunSummary } from './types';
import { JobCard, JobFacet, JobPanel, RunProgress, ScreeningFeedback } from './jobs-workflow';
import { CriteriaEditor } from './criteria-workflow';
import { ProfileEditor } from './profile-workflow';
import RankingHistory from './ranking-history';

const SETUP = { criteria: 'Search brief', profile: 'Résumé & skills' } as const;
const JOBS_PER_PAGE = 10;
const ACTIVE_PHASES = ['queued', 'collecting', 'screening'];
const JOB_VIEWS = [
  { id: 'review', label: 'Job inbox' },
  { id: 'applications', label: 'Applications' },
  { id: 'screened_out', label: 'Screened out' },
  { id: 'skipped', label: 'Skipped' },
] as const;
const terms = (values: string[]) => values.map((value) => value.trim()).filter(Boolean);

function WorkspaceLink({ href, onNavigate, ...props }: ComponentProps<'a'> & { href: string; onNavigate?: () => void }) {
  return <Link {...props} href={href} prefetch={false} onNavigate={event => {
    event.preventDefault();
    onNavigate?.();
    window.history.pushState(null, '', href);
  }} />;
}

export default function Workspace({ signOutAction }: { signOutAction?: () => Promise<void> }) {
  const searchParams = useSearchParams();
  const view = searchParams.get('view');
  const setup = view !== null && Object.hasOwn(SETUP, view);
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
  const title = section === 'runs' ? 'Search runs' : setup ? 'Search setup' : section === 'feedback' ? 'Screening feedback' : section === 'baseline' ? 'Ranking history' : jobView.label;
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
  const listKey = `${section}:${jobsQuery}`;
  const [pagination, setPagination] = useState({ listKey, index: 0 });
  const page = pagination.listKey === listKey ? pagination.index : 0;
  const runView = section === 'runs' ? 'history' : section === 'jobs' && queue === 'review' ? 'summary' : null;
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [runSummary, setRunSummary] = useState<RunSummary | null>(null);
  const [listing, setListing] = useState<({ listKey: string; page: number } & JobBrowse) | null>(null);
  const jobs = listing?.listKey === listKey && listing.page === page ? listing.jobs : null;
  const pageCount = listing?.listKey === listKey ? Math.ceil(listing.total / JOBS_PER_PAGE) : 0;
  const [selection, setSelection] = useState<{ listKey: string; job: JobDetail } | null>(null);
  const selected = selection?.listKey === listKey ? selection.job : null;
  const [visitedProfile, setVisitedProfile] = useState(section === 'profile');
  useEffect(() => { if (section === 'profile') setVisitedProfile(true); }, [section]);
  const [criteria, setCriteria] = useState<Criteria | null>(null);
  const refreshRequest = useRef(0);
  const runRequest = useRef(0);
  const detailRequest = useRef(0);
  const detailRefresh = useRef(0);
  const jobList = useRef<HTMLElement>(null);
  const jobDetail = useRef<HTMLElement>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const watching = (runView === 'history'
    ? runs?.some(run => ACTIVE_PHASES.includes(run.phase) || run.pending_assessments > 0)
    : runView === 'summary' && runSummary?.watching) ?? false;
  const [notice, setNotice] = useState<{ text: string; undo?: { id: string; version: string; decision_id: number } } | null>(null);

  const failed = useCallback((fallback: string) => (reason: unknown) =>
    setError(reason instanceof Error ? reason.message : fallback), []);
  // Run a user action behind a busy flag, replacing any earlier error with its own.
  async function attempt(fallback: string, action: () => Promise<void>, setPending = setBusy) {
    setPending(true);
    setError('');
    try { await action(); } catch (reason) { failed(fallback)(reason); } finally { setPending(false); }
  }

  const refreshJobs = useCallback(async (includeFirstDetail = false) => {
    if (section !== 'jobs') return;
    const request = ++refreshRequest.current;
    const query = `${jobsQuery}&limit=${JOBS_PER_PAGE}&offset=${page * JOBS_PER_PAGE}`;
    const nextListing = await api<JobBrowse>(`jobs/browse?${query}${includeFirstDetail ? '&include_first_detail=true' : ''}`);
    if (request !== refreshRequest.current) return;
    setListing({ listKey, page, ...nextListing });
    const lastPage = Math.max(0, Math.ceil(nextListing.total / JOBS_PER_PAGE) - 1);
    if (page > lastPage) setPagination({ listKey, index: lastPage });
  }, [jobsQuery, listKey, page, section]);

  const refreshRuns = useCallback(async () => {
    const request = ++runRequest.current;
    if (runView === 'history') {
      const history = await api<Run[]>('runs');
      if (request === runRequest.current) setRuns(history);
    } else if (runView === 'summary') {
      const summary = await api<RunSummary>('runs/latest');
      if (request === runRequest.current) setRunSummary(summary);
    }
  }, [runView]);

  const showJob = useCallback(async (id: string) => {
    const request = ++detailRefresh.current;
    const job = await api<JobDetail>(`jobs/${id}`);
    if (request !== detailRefresh.current) return;
    setSelection((current) => current?.job.id === id && current.listKey === listKey ? { listKey, job } : current);
  }, [listKey]);

  useEffect(() => {
    void refreshJobs(window.matchMedia('(min-width: 761px)').matches).catch(failed('Could not load jobs'));
    return () => { refreshRequest.current += 1; };
  }, [failed, refreshJobs]);

  useEffect(() => {
    void refreshRuns().catch(failed('Could not load search runs'));
    return () => { runRequest.current += 1; };
  }, [failed, refreshRuns]);

  const selectedId = selected?.id;
  const refreshView = useCallback(() => Promise.all([
    refreshJobs(), refreshRuns(), selectedId ? showJob(selectedId) : undefined,
  ]), [refreshJobs, refreshRuns, selectedId, showJob]);

  useEffect(() => {
    if (section !== 'jobs' && section !== 'runs') return;
    const onFocus = () => void refreshView().catch(failed('Could not refresh status'));
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [section, failed, refreshView]);

  useEffect(() => {
    if (!watching && section !== 'runs') return;
    let refreshing = false;
    const timer = window.setInterval(() => {
      if (refreshing || document.hidden) return;
      refreshing = true;
      void refreshView()
        .catch(failed('Could not refresh status')).finally(() => { refreshing = false; });
    }, watching ? 3500 : 30_000);
    return () => window.clearInterval(timer);
  }, [watching, section, failed, refreshView]);

  useEffect(() => {
    if (section !== 'criteria' || criteria) return;
    void api<Criteria>('criteria').then(setCriteria).catch(failed('Could not load search criteria'));
  }, [section, criteria, failed]);

  const openJob = useCallback(async (id: string, prefetched?: JobDetail | null) => {
    const request = ++detailRequest.current;
    const job = prefetched?.id === id ? prefetched : await api<JobDetail>(`jobs/${id}`);
    if (request !== detailRequest.current) return;
    setSelection({ listKey, job });
    setError('');
    jobDetail.current?.scrollTo(0, 0);
    if (window.matchMedia('(max-width: 760px)').matches) {
      window.requestAnimationFrame(() => jobDetail.current?.scrollIntoView({ block: 'start' }));
    }
  }, [listKey]);

  const firstId = jobs?.[0]?.id;
  const firstDetail = firstId ? listing?.first_detail : null;
  useEffect(() => {
    if (firstId && !selectedId && window.matchMedia('(min-width: 761px)').matches) {
      void openJob(firstId, firstDetail).catch(failed('Could not open this role'));
    }
  }, [firstId, firstDetail, selectedId, openJob, failed]);
  useEffect(() => () => { detailRequest.current += 1; }, [listKey, page]);

  const runSearch = () => attempt('Could not start run', async () => {
    await send('runs', 'POST', { kind: 'search' });
    setNotice({ text: 'Search queued' });
    await refreshView();
  });

  const keepJob = () => attempt('Could not save review', async () => {
    if (!selected) return;
    await send(`jobs/${selected.id}/review`, 'POST', { decision: 'accept', version: selected.version, note: '' });
    setNotice({ text: 'Job kept' });
    await Promise.all([showJob(selected.id), refreshJobs()]);
  });

  const updateApplication = (status: string) => attempt('Could not update status', async () => {
    if (!selected) return;
    try {
      await send(`jobs/${selected.id}/application`, 'PUT', { status, expected_status: selected.status });
    } catch (reason) {
      await Promise.allSettled([showJob(selected.id), refreshJobs()]);
      throw reason;
    }
    setNotice({ text: status === 'Submitted' ? 'Application marked submitted' : 'Application status updated' });
    await Promise.all([showJob(selected.id), refreshJobs()]);
  });

  const decide = (action: 'skip' | 'restore', reason: string, id: string, version: string, expected_status?: string) =>
    attempt('Could not save this decision', async () => {
      try {
        const { decision_id } = await send<{ decision_id?: number }>(`jobs/${id}/${action}`, 'POST', { version, reason, expected_status });
        setNotice({ text: action === 'skip' ? 'Moved to Skipped.' : 'Restored to Job inbox.',
          undo: decision_id ? { id, version, decision_id } : undefined });
      } catch (error) {
        await Promise.allSettled([showJob(id), refreshJobs()]);
        throw error;
      }
      await refreshJobs();
      clearSelection();
    });

  const undo = () => attempt('Could not undo this decision', async () => {
    if (!notice?.undo) return;
    const { id, version, decision_id } = notice.undo;
    await send(`jobs/${id}/undo`, 'POST', { version, decision_id });
    setNotice({ text: 'Decision undone.' });
    await Promise.all([showJob(id), refreshJobs()]);
  });

  const saveCriteria = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    return attempt('Could not save search criteria', async () => {
      if (!criteria) return;
      setCriteria(await send<Criteria>('criteria', 'PUT', {
        ...criteria, titles: terms(criteria.titles), skills: terms(criteria.skills), avoid: terms(criteria.avoid),
      }));
      setNotice({ text: 'Search brief saved.' });
    });
  };

  function clearSelection() {
    detailRequest.current += 1;
    setError('');
    setSelection(null);
  }

  function changePage(index: number) {
    clearSelection();
    setPagination({ listKey, index });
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
  const latest = runSummary?.latest;
  const sourceFailures = latest?.source_failure_count ?? 0;
  const monitorLabel = !runSummary ? 'Search runs' : !latest ? 'No searches yet' : latest.phase === 'error' ? 'Search failed' :
    sourceFailures ? `${sourceFailures} source${sourceFailures === 1 ? '' : 's'} unavailable` :
    latest.phase === 'partial' ? 'Partial results' : watching ? 'Search in progress' : 'Up to date';
  const monitorWarning = latest && (latest.phase === 'partial' || latest.phase === 'error' || sourceFailures > 0);
  return <div className="app-shell">
    <a className="skip-link" href="#main-content">Skip to content</a>
    <div className="app-sidebar">
      <WorkspaceLink className="brand" href="/"><span className="brand-mark" aria-hidden="true">◎</span>Rolewatch</WorkspaceLink>
      <nav className="app-nav" aria-label="Workspace">
        {JOB_VIEWS.map(({ id, label }) => <WorkspaceLink key={id} href={id === 'review' ? '/' : `/?queue=${id}`}
          onNavigate={clearSelection} aria-current={section === 'jobs' && queue === id ? 'page' : undefined}>{label}{listing && <span className="nav-count">{listing.totals[id]}</span>}</WorkspaceLink>)}
        <hr/><WorkspaceLink href="/?view=runs" onNavigate={clearSelection} aria-current={section === 'runs' ? 'page' : undefined}>Search runs</WorkspaceLink>
        <WorkspaceLink href="/?view=criteria" onNavigate={clearSelection} aria-current={setup ? 'page' : undefined}>Search setup</WorkspaceLink>
        <WorkspaceLink href="/?view=feedback" onNavigate={clearSelection} aria-current={section === 'feedback' ? 'page' : undefined}>Screening feedback</WorkspaceLink>
      </nav>
      {signOutAction && <form className="sign-out" action={signOutAction}><button type="submit" className="quiet">Sign out</button></form>}
    </div>
    <main id="main-content" className="app-main" tabIndex={-1}>
    <header className="app-toolbar"><div><h1>{title}</h1></div>
      {((section === 'jobs' && queue === 'review') || section === 'runs') && <div className="top">
        {section === 'jobs' && <WorkspaceLink className={`monitor ${monitorWarning ? 'warning' : ''}`} href="/?view=runs">
          <strong>{monitorLabel}</strong>{latest && <small>{displayDate(latest.finished_at || latest.created_at)}</small>}</WorkspaceLink>}
        <button disabled={busy || watching} onClick={() => void runSearch()}>Run search</button>
      </div>}
    </header>
    {setup && <nav className="setup-tabs" aria-label="Search setup">{Object.entries(SETUP).map(([id, label]) =>
      <WorkspaceLink key={id} href={`/?view=${id}`} aria-current={section === id ? 'page' : undefined}>{label}</WorkspaceLink>)}</nav>}

    {error && <div className="error" role="alert"><span>{error}</span><button className="quiet" onClick={() => { setError(''); void refreshView().catch(failed('Could not load Rolewatch')); }}>Retry</button></div>}
    {notice && <div className="notice" role="status">{notice.text}{notice.undo && <button className="quiet" disabled={busy} onClick={() => void undo()}>Undo</button>}<button className="icon" aria-label="Dismiss message" onClick={() => setNotice(null)}>×</button></div>}

    {section === 'jobs' && <>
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
      <div className="list-heading"><span>{listing?.listKey === listKey ? `${listing.total} roles` : 'Loading roles…'}</span>
        {queue === 'review' && <div><label>Sort by <select value={sort} onChange={e=>changeFilter('sort', [e.target.value])}>
          <option value="recommended">Recommended</option><option value="newest">Newest posting</option></select></label>
          <WorkspaceLink href="/?view=baseline">Ranking history</WorkspaceLink></div>}</div>
      <div className="workspace">
        <section ref={jobList} className="jobs-list" aria-label={jobView.label}>
          {jobs === null ? <p className="empty-inline" role="status">Loading jobs…</p> :
            jobs.length ? jobs.map((job) => <JobCard key={job.id} job={job} selected={selected?.id === job.id} onOpen={() => void openJob(job.id).catch(failed('Could not open this role'))} />) :
            <div className="empty"><h2>{filtered ? 'No jobs match these filters' :
              queue === 'review' ? 'No jobs to review' : queue === 'applications' ? 'No applications yet' :
                queue === 'screened_out' ? 'No screened-out jobs' : 'No jobs yet'}</h2>
              {queue === 'review' && runSummary && !latest && <p>Select Run search to check for new openings.</p>}
            </div>}
          {pageCount > 1 && <nav className="pagination" aria-label="Job pages">
            <button className="quiet" disabled={page === 0} onClick={() => changePage(page - 1)}>Previous</button>
            <span aria-live="polite">Page {page + 1} of {pageCount}</span>
            <button className="quiet" disabled={page + 1 >= pageCount} onClick={() => changePage(page + 1)}>Next</button>
          </nav>}
        </section>
        <aside ref={jobDetail} className="jobdetail" aria-label="Job details" tabIndex={selected ? 0 : undefined}>
          {selected ? <JobPanel key={selected.id} job={selected} busy={busy} onClose={clearSelection}
            onKeep={keepJob} onSkip={(reason,id,version,status) => decide('skip',reason,id,version,status)} onRestore={(reason,id,version,status) => decide('restore',reason,id,version,status)} onApplication={updateApplication} /> :
            <div className="asideempty"><h3>Select a job</h3></div>}
        </aside>
      </div>
    </>}

    {section === 'baseline' && <RankingHistory />}
    {section === 'criteria' && <CriteriaEditor criteria={criteria} busy={busy} onSave={saveCriteria} onChange={setCriteria} />}
    {(visitedProfile || section === 'profile') && <div hidden={section !== 'profile'}><ProfileEditor /></div>}
    {section === 'feedback' && <ScreeningFeedback key={notice?.text} />}
    {section === 'runs' && <section className="runs-page">
      <SearchSchedule />
      <h2>Recent runs</h2>
      {runs === null && !error && <p>Loading search runs…</p>}
      {runs?.length === 0 && <p>No searches yet.</p>}
      {runs?.map((run, i) => <RunProgress key={run.created_at} run={run} earlierPending={i === 0 ? runs.slice(1).reduce((n,r)=>n+r.pending_assessments,0) : 0}/>)}
    </section>}
    </main>
  </div>;
}

function SearchSchedule() {
  const [times, setTimes] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { void api<{times:string[]}>('schedule').then(s=>setTimes(s.times.join(', '))).catch(e=>setMessage(e.message)); }, []);
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = (times || '').split(',').map(t=>t.trim()).filter(Boolean);
    if (values.some(t=>!/^([01]\d|2[0-3]):[0-5]\d$/.test(t))) { setMessage('Enter times as HH:MM, separated by commas.'); return; }
    setBusy(true);
    try {
      const saved=await send<{times:string[]}>('schedule','PUT',{times:values});
      setTimes(saved.times.join(', '));setMessage(saved.times.length ? 'Schedule saved.' : 'Scheduled searches paused.');
    } catch (e) { setMessage(e instanceof Error ? e.message : 'Could not save schedule'); }
    finally { setBusy(false); }
  }
  return <details className="panel schedule"><summary>Search schedule</summary>
    <form onSubmit={save}>
      <label>Daily times · São Paulo<input value={times ?? ''} disabled={times===null} placeholder="08:00, 19:00" onChange={e=>setTimes(e.target.value)}/></label>
      <p>Use 24-hour times separated by commas. Leave blank to pause scheduled searches.</p>
      <button disabled={busy || times===null}>Save schedule</button><span role="status">{message}</span>
    </form>
  </details>;
}
