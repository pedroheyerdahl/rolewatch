'use client';

import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Suspense, useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, send } from './api-client';
import { STATUSES, type Criteria, type Fact, type JobBrowse, type JobDetail, type JobFacetName, type Profile, type ResumeCandidate, type ResumePreview, type Run, type Section } from './types';
import { JobCard, JobFacet, JobPanel, RunProgress } from './jobs-workflow';
import { CriteriaEditor } from './criteria-workflow';
import { ProfileEditor } from './profile-workflow';
import BaselineWorkflow from './baseline-workflow';

const NAVIGATION: { id: Section; label: string }[] = [
  { id: 'jobs', label: 'Jobs' },
  { id: 'criteria', label: 'Search criteria' }, { id: 'profile', label: 'Profile' },
  { id: 'baseline', label: 'Baseline' },
];
const sectionHref = (section: Section) => section === 'jobs' ? '/' : `/?view=${section}`;
const JOBS_PER_PAGE = 10;
const ACTIVE_PHASES = ['queued', 'collecting', 'screening'];
const JOB_VIEWS = [
  { id: 'review', label: 'To review' },
  { id: 'applications', label: 'Applications' },
  { id: 'screened_out', label: 'Screened out' },
  { id: 'all', label: 'All jobs' },
] as const;
const terms = (values: string[]) => values.map((value) => value.trim()).filter(Boolean);

export default function Home() {
  return <Suspense fallback={<main className="shell-loading">Loading Rolewatch…</main>}>
    <Workspace />
  </Suspense>;
}

function Workspace() {
  const searchParams = useSearchParams();
  const active = NAVIGATION.find((item) => item.id === searchParams.get('view')) ?? NAVIGATION[0];
  const section = active.id;
  const requestedDays = searchParams.get('days');
  const days = requestedDays === '7' || requestedDays === '30' ? requestedDays : '';
  const filters = {
    title: searchParams.getAll('title'), place: searchParams.getAll('place'),
    status: searchParams.getAll('status').filter((value) => STATUSES.includes(value) || value === 'Needs review'),
  };
  const queue = JOB_VIEWS.find(({ id }) => id === searchParams.get('queue'))?.id ??
    (filters.status.length ? 'all' : 'review');
  const query = new URLSearchParams({ queue });
  if (days) query.set('days', days);
  for (const [name, values] of Object.entries(filters)) {
    values.forEach((value) => query.append(name, value));
  }
  const jobsQuery = query.toString();
  const listKey = `${section}:${jobsQuery}`;
  const [pagination, setPagination] = useState({ listKey, index: 0 });
  const page = pagination.listKey === listKey ? pagination.index : 0;
  const [runs, setRuns] = useState<Run[]>([]);
  const [listing, setListing] = useState<({ listKey: string; page: number } & JobBrowse) | null>(null);
  const jobs = listing?.listKey === listKey && listing.page === page ? listing.jobs : null;
  const pageCount = listing?.listKey === listKey ? Math.ceil(listing.total / JOBS_PER_PAGE) : 0;
  const [selection, setSelection] = useState<{ listKey: string; job: JobDetail } | null>(null);
  const selected = selection?.listKey === listKey ? selection.job : null;
  const [profile, setProfile] = useState<Profile | null>(null);
  const [criteria, setCriteria] = useState<Criteria | null>(null);
  const [resumeText, setResumeText] = useState('');
  const [resumePreview, setResumePreview] = useState<ResumePreview | null>(null);
  const [resumeBusy, setResumeBusy] = useState(false);
  const previewRequest = useRef(0);
  const refreshRequest = useRef(0);
  const detailRequest = useRef(0);
  const detailRefresh = useRef(0);
  const jobList = useRef<HTMLElement>(null);
  const jobDetail = useRef<HTMLElement>(null);
  const [languagesDraft, setLanguagesDraft] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [watching, setWatching] = useState(false);
  const [notice, setNotice] = useState('');

  const failed = useCallback((fallback: string) => (reason: unknown) =>
    setError(reason instanceof Error ? reason.message : fallback), []);
  // Run a user action behind a busy flag, replacing any earlier error with its own.
  async function attempt(fallback: string, action: () => Promise<void>, setPending = setBusy) {
    setPending(true);
    setError('');
    try { await action(); } catch (reason) { failed(fallback)(reason); } finally { setPending(false); }
  }

  const refresh = useCallback(async () => {
    const request = ++refreshRequest.current;
    const [nextListing, nextRuns] = await Promise.all([
      section === 'jobs' ? api<JobBrowse>(`jobs/browse?${jobsQuery}&limit=${JOBS_PER_PAGE}&offset=${page * JOBS_PER_PAGE}`) : null,
      api<Run[]>('runs'),
    ]);
    if (request !== refreshRequest.current) return;
    setRuns(nextRuns);
    if (nextListing) {
      setListing({ listKey, page, ...nextListing });
      const lastPage = Math.max(0, Math.ceil(nextListing.total / JOBS_PER_PAGE) - 1);
      if (page > lastPage) setPagination({ listKey, index: lastPage });
    }
    setWatching(nextRuns.some((run) => ACTIVE_PHASES.includes(run.phase) || run.pending_assessments > 0));
  }, [jobsQuery, listKey, page, section]);

  const showJob = useCallback(async (id: string) => {
    const request = ++detailRefresh.current;
    const job = await api<JobDetail>(`jobs/${id}`);
    if (request !== detailRefresh.current) return;
    setSelection((current) => current?.job.id === id && current.listKey === listKey ? { listKey, job } : current);
  }, [listKey]);

  useEffect(() => { void refresh().catch(failed('Could not load Rolewatch')); }, [failed, refresh]);

  const selectedId = selected?.id;
  const refreshView = useCallback(() => Promise.all([refresh(), selectedId ? showJob(selectedId) : undefined]),
    [refresh, selectedId, showJob]);

  useEffect(() => {
    if (section !== 'jobs') return;
    const onFocus = () => void refreshView().catch(failed('Could not refresh status'));
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [section, failed, refreshView]);

  useEffect(() => {
    if (!watching) return;
    let refreshing = false;
    const timer = window.setInterval(() => {
      if (refreshing) return;
      refreshing = true;
      void refreshView()
        .catch(failed('Could not refresh status')).finally(() => { refreshing = false; });
    }, 1800);
    return () => window.clearInterval(timer);
  }, [watching, failed, refreshView]);

  useEffect(() => {
    if (section !== 'profile' || profile) return;
    void api<Profile>('profile').then((nextProfile) => {
      setProfile(nextProfile);
      setLanguagesDraft(nextProfile.languages.join(', '));
    }).catch(failed('Could not load profile'));
  }, [section, profile, failed]);

  useEffect(() => {
    if (section !== 'criteria' || criteria) return;
    void api<Criteria>('criteria').then(setCriteria).catch(failed('Could not load search criteria'));
  }, [section, criteria, failed]);

  async function openJob(id: string) {
    const request = ++detailRequest.current;
    const job = await api<JobDetail>(`jobs/${id}`);
    if (request !== detailRequest.current) return;
    setSelection({ listKey, job });
    setError('');
    jobDetail.current?.scrollTo(0, 0);
    if (window.matchMedia('(max-width: 1020px)').matches) {
      window.requestAnimationFrame(() => jobDetail.current?.scrollIntoView({ block: 'start' }));
    }
  }

  const runSearch = () => attempt('Could not start run', async () => {
    await send('runs', 'POST', { kind: 'search' });
    setNotice('Search queued');
    await refresh();
  });

  const review = (decision: 'accept' | 'decline') => attempt('Could not save review', async () => {
    if (!selected) return;
    await send(`jobs/${selected.id}/review`, 'POST', { decision, version: selected.version, note: '' });
    setNotice(decision === 'accept' ? 'Job kept' : 'Job skipped');
    await Promise.all([showJob(selected.id), refresh()]);
  });

  const updateApplication = (status: string) => attempt('Could not update status', async () => {
    if (!selected) return;
    try {
      await send(`jobs/${selected.id}/application`, 'PUT', { status, expected_status: selected.status });
    } catch (reason) {
      await Promise.allSettled([showJob(selected.id), refresh()]);
      throw reason;
    }
    setNotice(status === 'Submitted' ? 'Application marked submitted' :
      status === 'Decided not to apply' ? 'Job skipped' : 'Application status updated');
    await Promise.all([showJob(selected.id), refresh()]);
  });

  const restore = () => attempt('Could not restore this job', async () => {
    if (!selected) return;
    try {
      await send(`jobs/${selected.id}/restore`, 'POST', { version: selected.version });
    } catch (reason) {
      await Promise.allSettled([showJob(selected.id), refresh()]);
      throw reason;
    }
    clearSelection();
    setNotice('Job restored to your review queue.');
    await refresh();
  });

  const saveProfile = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    return attempt('Could not save profile', async () => {
      if (!profile) return;
      const saved = await send<Profile>('profile', 'PUT', { facts: profile.facts, languages: terms(languagesDraft.split(',')) });
      setProfile(saved);
      setLanguagesDraft(saved.languages.join(', '));
      setNotice('Profile saved');
    });
  };

  const saveCriteria = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    return attempt('Could not save search criteria', async () => {
      if (!criteria) return;
      setCriteria(await send<Criteria>('criteria', 'PUT', {
        ...criteria, titles: terms(criteria.titles), skills: terms(criteria.skills), avoid: terms(criteria.avoid),
      }));
      setNotice('Search criteria saved.');
    });
  };

  const previewResume = (file?: File) => attempt('Could not preview résumé', async () => {
    if (file && file.type !== 'application/pdf' && !file.name.toLowerCase().endsWith('.pdf')) throw new Error('Choose a PDF file.');
    const request = ++previewRequest.current;
    setResumePreview(null);
    const result = await api<Omit<ResumePreview, 'candidates'> & { candidates: Omit<ResumeCandidate, 'selected'>[] }>('profile/resume/preview', {
      method: 'POST',
      ...(file ? { headers: { 'Content-Type': 'application/pdf', 'X-Resume-Name': encodeURIComponent(file.name) }, body: file }
        : { body: JSON.stringify({ text: resumeText }) }),
    });
    if (request === previewRequest.current) setResumePreview({ ...result, candidates: result.candidates.map((candidate) => ({ ...candidate, selected: true })) });
  }, setResumeBusy);

  const saveResume = () => attempt('Could not save résumé experience', async () => {
    if (!resumePreview) return;
    const previousIds = new Set(profile?.facts.map((fact) => fact.id));
    const saved = await send<Profile>('profile/resume', 'PUT', {
      filename: resumePreview.filename,
      candidates: resumePreview.candidates.filter((candidate) => candidate.selected).map(({ source, text }) => ({ source, text })),
    });
    setProfile(saved);
    setResumePreview(null);
    setResumeText('');
    const added = saved.facts.filter((fact) => !previousIds.has(fact.id)).length;
    setNotice(added ? `Added ${added} experience ${added === 1 ? 'statement' : 'statements'}.` : 'Résumé saved.');
  }, setResumeBusy);

  function setFact(index: number, field: keyof Fact, value: string) {
    if (!profile) return;
    const facts = profile.facts.map((fact, position) => position === index ? { ...fact, [field]: value } : fact);
    setProfile({ ...profile, facts });
  }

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

  function changeFilter(name: JobFacetName | 'days', values: string[]) {
    const query = new URLSearchParams(window.location.search);
    query.set('queue', queue);
    query.delete(name);
    values.forEach((value) => query.append(name, value));
    clearSelection();
    window.history.pushState(null, '', `/?${query}`);
  }

  function viewHref(id: typeof queue) {
    const query = new URLSearchParams(searchParams.toString());
    query.set('queue', id);
    query.delete('status');
    return `/?${query}`;
  }

  const filtered = filters.title.length > 0 || filters.place.length > 0 || filters.status.length > 0 || !!days;

  return <div className="app-shell">
    <a className="skip-link" href="#main-content">Skip to content</a>
    <div className="app-sidebar">
      <Link className="brand" href="/">rolewatch<span aria-hidden="true">●</span></Link>
      <nav className="app-nav" aria-label="Main navigation">
        {NAVIGATION.map((item) => <Link key={item.id} href={sectionHref(item.id)}
          aria-current={section === item.id ? 'page' : undefined}
          onClick={clearSelection}>
          {item.label}
        </Link>)}
      </nav>
    </div>
    <main id="main-content" className="app-main" tabIndex={-1}>
    <header className="app-toolbar">
      <div className="top">
        {section === 'jobs' && <button disabled={busy || watching} onClick={() => void runSearch()}>Run search</button>}
      </div>
    </header>

    {error && <div className="error" role="alert"><span>{error}</span><button className="quiet" onClick={() => { setError(''); void refresh().catch(failed('Could not load Rolewatch')); }}>Retry</button></div>}
    {notice && <div className="notice" role="status">{notice}<button className="icon" aria-label="Dismiss message" onClick={() => setNotice('')}>×</button></div>}

    {section === 'jobs' && <>
      <h1 className="view-title">{active.label}</h1>
      {runs[0] && <RunProgress run={runs[0]}
        earlierPending={runs.slice(1).reduce((total, run) => total + run.pending_assessments, 0)} />}
      <nav className="job-views" aria-label="Job views">
        {JOB_VIEWS.map(({ id, label }) => <Link key={id} href={viewHref(id)}
          aria-current={queue === id ? 'page' : undefined} onClick={clearSelection}>{label}</Link>)}
      </nav>
      <div className="jobs-filters" role="group" aria-label="Filter jobs">
        <JobFacet label="Title" options={listing?.facets.title ?? []} selected={filters.title} searchable onChange={(values) => changeFilter('title', values)} />
        <JobFacet label="Location" options={listing?.facets.place ?? []} selected={filters.place} searchable onChange={(values) => changeFilter('place', values)} />
        <JobFacet label="Status" options={listing?.facets.status ?? []} selected={filters.status} onChange={(values) => changeFilter('status', values)} />
        <select className="date-filter" aria-label="Date" value={days}
          onChange={(event) => changeFilter('days', event.currentTarget.value ? [event.currentTarget.value] : [])}>
          <option value="">Any date</option>
          <option value="7">Last 7 days</option>
          <option value="30">Last 30 days</option>
        </select>
        {filtered && <Link href={`/?queue=${queue}`} onClick={clearSelection}>Clear filters</Link>}
      </div>
      <div className="workspace">
        <section ref={jobList} className="jobs-list" aria-label={active.label}>
          {jobs === null ? <p className="empty-inline" role="status">Loading jobs…</p> :
            jobs.length ? jobs.map((job) => <JobCard key={job.id} job={job} selected={selected?.id === job.id} onOpen={() => void openJob(job.id).catch(failed('Could not open this role'))} />) :
            <div className="empty"><h2>{filtered ? 'No jobs match these filters' :
              queue === 'review' ? 'No jobs to review' : queue === 'applications' ? 'No applications yet' :
                queue === 'screened_out' ? 'No screened-out jobs' : 'No jobs yet'}</h2>
              {!runs[0] && <p>Select Run search to check for new openings.</p>}
            </div>}
          {pageCount > 1 && <nav className="pagination" aria-label="Job pages">
            <button className="quiet" disabled={page === 0} onClick={() => changePage(page - 1)}>Previous</button>
            <span aria-live="polite">Page {page + 1} of {pageCount}</span>
            <button className="quiet" disabled={page + 1 >= pageCount} onClick={() => changePage(page + 1)}>Next</button>
          </nav>}
        </section>
        <aside ref={jobDetail} className="jobdetail" aria-label="Job details" tabIndex={selected ? 0 : undefined}>
          {selected ? <JobPanel key={selected.id} job={selected} busy={busy} onClose={clearSelection}
            onReview={review} onRestore={restore} onApplication={updateApplication} /> :
            <div className="asideempty"><h3>Select a job</h3></div>}
        </aside>
      </div>
    </>}

    {section === 'baseline' && <BaselineWorkflow />}
    {section === 'criteria' && <CriteriaEditor criteria={criteria} busy={busy} onSave={saveCriteria} onChange={setCriteria} />}
    {section === 'profile' && <ProfileEditor profile={profile} languagesDraft={languagesDraft} busy={busy} resumeBusy={resumeBusy}
      resumeText={resumeText} resumePreview={resumePreview} onResumeText={setResumeText} onResumeFile={(file) => void previewResume(file)}
      onPreviewPaste={() => void previewResume()} onResumeCandidate={(id, patch) => setResumePreview((current) => current ? ({ ...current, candidates: current.candidates.map((candidate) => candidate.id === id ? { ...candidate, ...patch } : candidate) }) : current)}
      onSaveResume={saveResume} onCancelResume={() => { setResumePreview(null); setError(''); }} onSave={saveProfile}
      onLanguages={setLanguagesDraft} onFact={setFact}
      onAddFact={() => profile && setProfile({ ...profile, facts: [...profile.facts, { id: `fact-${Date.now()}`, text: '' }] })}
      onRemoveFact={(index) => profile && setProfile({ ...profile, facts: profile.facts.filter((_, position) => position !== index) })} />}
    </main>
  </div>;
}
