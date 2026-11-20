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

const NAVIGATION: { id: Section; label: string }[] = [
  { id: 'jobs', label: 'Jobs' },
  { id: 'criteria', label: 'Search criteria' }, { id: 'profile', label: 'Profile' },
];
const sectionHref = (section: Section) => section === 'jobs' ? '/' : `/?view=${section}`;
const APPLICATION_STATUSES = STATUSES.filter((status) => status !== 'Not applied yet' && status !== 'Decided not to apply');
const JOBS_PER_PAGE = 10;

export default function Home() {
  return <Suspense fallback={<main className="shell-loading">Loading Rolewatch…</main>}>
    <Workspace />
  </Suspense>;
}

function Workspace() {
  const searchParams = useSearchParams();
  const active = NAVIGATION.find((item) => item.id === searchParams.get('view')) ?? NAVIGATION[0];
  const section = active.id;
  const criteriaScreen = section === 'criteria';
  const legacyFilter = searchParams.get('filter');
  const oldScreening = searchParams.get('screening') || legacyFilter;
  const statuses = searchParams.getAll('status').filter((value) => STATUSES.includes(value) || value === 'Needs review');
  if (!statuses.length && legacyFilter === 'applied') statuses.push(...APPLICATION_STATUSES);
  if (!statuses.length && legacyFilter === 'skipped') statuses.push('Decided not to apply');
  if (!statuses.length && oldScreening === 'review') statuses.push('Needs review');
  if (!statuses.length && oldScreening === 'matches') statuses.push('Not applied yet');
  const q = searchParams.get('q') || '';
  const location = searchParams.get('location') || '';
  const requestedDays = searchParams.get('days');
  const days = requestedDays === '7' || requestedDays === '30' ? requestedDays : '';
  const filters = { title: searchParams.getAll('title'), place: searchParams.getAll('place'), status: statuses };
  const query = new URLSearchParams({ q, location });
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
  const jobList = useRef<HTMLElement>(null);
  const jobDetail = useRef<HTMLElement>(null);
  const [languagesDraft, setLanguagesDraft] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [watching, setWatching] = useState(false);
  const [notice, setNotice] = useState('');

  const refresh = useCallback(async () => {
    const request = ++refreshRequest.current;
    const [nextListing, nextRuns] = await Promise.all([
      section === 'jobs' ? api<JobBrowse>(`/api/jobs/browse?${jobsQuery}&limit=${JOBS_PER_PAGE}&offset=${page * JOBS_PER_PAGE}`) : null,
      api<Run[]>('/api/runs'),
    ]);
    if (request !== refreshRequest.current) return;
    setRuns(nextRuns);
    if (nextListing) {
      setListing({ listKey, page, ...nextListing });
      const lastPage = Math.max(0, Math.ceil(nextListing.total / JOBS_PER_PAGE) - 1);
      if (page > lastPage) setPagination({ listKey, index: lastPage });
    }
    const activeRuns = nextRuns.some((run) => ['queued', 'collecting', 'screening'].includes(run.phase) || run.pending_assessments > 0);
    setWatching(activeRuns || !!nextListing?.jobs.some((job) => job.outcome === 'queued' || job.outcome === 'running'));
  }, [jobsQuery, listKey, page, section]);

  useEffect(() => {
    void refresh().catch((reason: unknown) => setError(reason instanceof Error ? reason.message : 'Could not load Rolewatch'));
  }, [refresh]);

  const selectedId = selected?.id;
  useEffect(() => {
    if (!watching) return;
    let refreshing = false;
    let cancelled = false;
    const timer = window.setInterval(() => {
      if (refreshing) return;
      refreshing = true;
      void refresh().then(async () => {
        if (selectedId && !cancelled) {
          const detail = await api<JobDetail>(`/api/jobs/${selectedId}`);
          if (cancelled) return;
          setSelection((current) => current?.job.id === detail.id && current.listKey === listKey
            ? { listKey, job: detail } : current);
        }
      }).catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Could not refresh status');
      }).finally(() => { refreshing = false; });
    }, 1800);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [watching, refresh, selectedId, listKey]);

  useEffect(() => {
    if (section !== 'profile' || profile) return;
    void api<Profile>('/api/profile').then((nextProfile) => {
      setProfile(nextProfile);
      setLanguagesDraft(nextProfile.languages.join(', '));
    })
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : 'Could not load profile'));
  }, [section, profile]);

  useEffect(() => {
    if (!criteriaScreen || criteria) return;
    void api<Criteria>('/api/criteria').then(setCriteria)
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : 'Could not load search criteria'));
  }, [criteriaScreen, criteria]);

  async function openJob(id: string) {
    const request = ++detailRequest.current;
    try {
      const detail = await api<JobDetail>(`/api/jobs/${id}`);
      if (request !== detailRequest.current) return;
      setSelection({ listKey, job: detail });
      setError('');
      jobDetail.current?.scrollTo(0, 0);
      if (window.matchMedia('(max-width: 1020px)').matches) {
        window.requestAnimationFrame(() => jobDetail.current?.scrollIntoView({ block: 'start' }));
      }
      if (detail.outcome === 'queued' || detail.outcome === 'running') setWatching(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not open this role');
    }
  }

  async function runSearch() {
    setBusy(true);
    setError('');
    try {
      await send('/api/runs', 'POST', { kind: 'search' });
      setNotice('Search queued');
      setWatching(true);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not start run');
    } finally { setBusy(false); }
  }

  async function review(decision: 'accept' | 'decline') {
    if (!selected) return;
    setBusy(true);
    try {
      await send(`/api/jobs/${selected.id}/review`, 'POST', { decision, version: selected.version, note: '' });
      setNotice(decision === 'accept' ? 'Job kept' : 'Job skipped');
      setWatching(true);
      await refresh();
      await openJob(selected.id);
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not save review'); }
    finally { setBusy(false); }
  }

  async function updateApplication(patch: { status: string }) {
    if (!selected) return;
    setBusy(true);
    try {
      await send(`/api/jobs/${selected.id}/application`, 'PUT', patch);
      const job = await api<JobDetail>(`/api/jobs/${selected.id}`);
      setSelection((current) => current?.job.id === selected.id && current.listKey === listKey
        ? { listKey, job } : current);
      await refresh();
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not update status'); }
    finally { setBusy(false); }
  }

  async function saveProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!profile) return;
    setBusy(true);
    try {
      const saved = await send<Profile>('/api/profile', 'PUT', {
        ...profile,
        languages: languagesDraft.split(',').map((value) => value.trim()).filter(Boolean),
      });
      setProfile(saved);
      setLanguagesDraft(saved.languages.join(', '));
      setNotice('Profile saved');
      setError('');
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not save profile'); }
    finally { setBusy(false); }
  }

  async function saveCriteria(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!criteria) return;
    setBusy(true);
    try {
      const saved = await send<Criteria>('/api/criteria', 'PUT', {
        ...criteria,
        titles: criteria.titles.map((value) => value.trim()).filter(Boolean),
        skills: criteria.skills.map((value) => value.trim()).filter(Boolean),
      });
      setCriteria(saved);
      setNotice('Search criteria saved');
      setError('');
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not save search criteria'); }
    finally { setBusy(false); }
  }

  async function previewResume(file?: File) {
    if (file && file.type !== 'application/pdf' && !file.name.toLowerCase().endsWith('.pdf')) {
      setError('Choose a PDF file.');
      return;
    }
    const request = ++previewRequest.current;
    setResumeBusy(true);
    setError('');
    setResumePreview(null);
    try {
      const response = await fetch('/api/profile/resume/preview', {
        method: 'POST',
        headers: file ? { 'Content-Type': 'application/pdf', 'X-Resume-Name': encodeURIComponent(file.name) } : { 'Content-Type': 'application/json' },
        body: file || JSON.stringify({ text: resumeText }),
      });
      if (!response.ok) {
        const problem: { detail?: unknown } = await response.json().catch(() => ({}));
        throw new Error(typeof problem.detail === 'string' ? problem.detail : `Resume preview failed (${response.status})`);
      }
      const result = await response.json() as Omit<ResumePreview, 'candidates'> & { candidates: Omit<ResumeCandidate, 'selected'>[] };
      if (request === previewRequest.current) setResumePreview({ ...result, candidates: result.candidates.map((candidate) => ({ ...candidate, selected: true })) });
    } catch (reason) {
      if (request === previewRequest.current) setError(reason instanceof Error ? reason.message : 'Could not preview résumé');
    } finally { if (request === previewRequest.current) setResumeBusy(false); }
  }

  async function saveResume() {
    if (!resumePreview) return;
    setResumeBusy(true);
    try {
      const previousIds = new Set(profile?.facts.map((fact) => fact.id));
      const saved = await send<Profile>('/api/profile/resume', 'PUT', {
        filename: resumePreview.filename,
        candidates: resumePreview.candidates.filter((candidate) => candidate.selected).map(({ source, text }) => ({ source, text })),
      });
      setProfile(saved);
      setResumePreview(null);
      setResumeText('');
      const added = saved.facts.filter((fact) => !previousIds.has(fact.id)).length;
      setNotice(added ? `Added ${added} experience ${added === 1 ? 'statement' : 'statements'}.` : 'Résumé saved.');
      setError('');
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not save résumé experience'); }
    finally { setResumeBusy(false); }
  }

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
    query.delete(name);
    if (name === 'status') {
      query.delete('filter');
      query.delete('screening');
    }
    values.forEach((value) => query.append(name, value));
    clearSelection();
    window.history.pushState(null, '', query.size ? `/?${query}` : '/');
  }
  const searchInProgress = runs.some((run) => ['queued', 'collecting', 'screening'].includes(run.phase));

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
        {section === 'jobs' && <button disabled={busy || searchInProgress} onClick={() => void runSearch()}>Run search</button>}
      </div>
    </header>

    {error && <div className="error" role="alert"><span>{error}</span><button className="quiet" onClick={() => { setError(''); void refresh(); }}>Retry</button></div>}
    {notice && <div className="notice" role="status">{notice}<button className="icon" aria-label="Dismiss message" onClick={() => setNotice('')}>×</button></div>}

    {section === 'jobs' && <>
      <h1 className="view-title">{active.label}</h1>
      {runs[0] && <RunProgress run={runs[0]} />}
      <div className="jobs-filters" role="group" aria-label="Filter jobs">
        <JobFacet label="Title" options={listing?.facets.title ?? []} selected={filters.title} searchable onChange={(values) => changeFilter('title', values)} />
        <JobFacet label="Location" options={listing?.facets.place ?? []} selected={filters.place} searchable onChange={(values) => changeFilter('place', values)} />
        <JobFacet label="Status" options={listing?.facets.status ?? []} selected={statuses} onChange={(values) => changeFilter('status', values)} />
        <select className="date-filter" aria-label="Date" value={days}
          onChange={(event) => changeFilter('days', event.currentTarget.value ? [event.currentTarget.value] : [])}>
          <option value="">Any date</option>
          <option value="7">Last 7 days</option>
          <option value="30">Last 30 days</option>
        </select>
        {(filters.title.length > 0 || filters.place.length > 0 || statuses.length > 0 || q || location || days) &&
          <Link href="/" onClick={clearSelection}>Clear filters</Link>}
      </div>
      <div className="workspace">
        <section ref={jobList} className="jobs-list" aria-label={active.label}>
          {jobs === null ? <p className="empty-inline" role="status">Loading jobs…</p> :
            jobs.length ? jobs.map((job) => <JobCard key={job.id} job={job} selected={selected?.id === job.id} onOpen={() => void openJob(job.id)} />) :
            <div className="empty"><h2>No jobs match these filters</h2>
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
            onReview={review} onApplication={updateApplication} /> :
            <div className="asideempty"><h3>Select a job</h3></div>}
        </aside>
      </div>
    </>}

    {criteriaScreen && <CriteriaEditor criteria={criteria} busy={busy} onSave={saveCriteria} onChange={setCriteria} />}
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
