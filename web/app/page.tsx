'use client';

import { FormEvent, useCallback, useEffect, useState } from 'react';

type JobRow = {
  id: string; title: string; company: string; url: string; location: string | null;
  salary: string | null; outcome: string; reason: string; status: string;
  review_pending: boolean; updated_at: string;
};
type Evidence = { quote: string; fact_ids: string[] };
type Fact = { id: string; text: string };
type JobDetail = JobRow & {
  version: string;
  description: string; evidence: Evidence[]; profile_facts: Fact[];
  uncertainties: string[]; review_question: string | null;
  verification: { outcome: string; reason: string; evidence: Evidence[] } | null;
};
type Summary = { mode: string; jobs: number; matches: number; needs_review: number; applications: number; sources: number };
type SourceReceipt = { id: string; name: string; state: string; seen: number; error: string | null };
type Run = {
  id: string; kind: 'demo' | 'live'; state: string; created_at: string; finished_at: string | null;
  seen: number; new_versions: number; model_calls: number; input_tokens: number; output_tokens: number;
  error: string | null; sources: SourceReceipt[]; pending_assessments: number;
  waiting_for_review: number; failed_assessments: number;
};
type Source = { id: string; name: string; kind: string; url: string; enabled: boolean };
type Profile = { facts: Fact[]; languages: string[]; country: string; salary_reference: number; salary_preferred: number };
type View = 'inbox' | 'applications' | 'all';
type Screen = 'jobs' | 'coverage' | 'profile';
const STATUSES = ['Not applied yet', 'Incomplete', 'Submitted', 'Interviewing', 'Offer', 'Rejected', 'Unknown', 'Decided not to apply'];

async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  });
  if (!response.ok) {
    const problem: { detail?: unknown } = await response.json().catch(() => ({}));
    throw new Error(typeof problem.detail === 'string' ? problem.detail : `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

function send<T>(url: string, method: 'POST' | 'PUT', body: unknown) {
  return api<T>(url, { method, body: JSON.stringify(body) });
}

function displayDate(value: string | null) {
  return value ? new Date(value).toLocaleString() : 'In progress';
}

export default function Home() {
  const [screen, setScreen] = useState<Screen>('jobs');
  const [view, setView] = useState<View>('inbox');
  const [page, setPage] = useState(0);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [jobs, setJobs] = useState<JobRow[]>([]);
  const [selected, setSelected] = useState<JobDetail | null>(null);
  const [similar, setSimilar] = useState<JobRow[]>([]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [sources, setSources] = useState<Source[]>([]);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [languagesDraft, setLanguagesDraft] = useState('');
  const [sourceForm, setSourceForm] = useState({ name: '', kind: 'ashby', url: '' });
  const [sourceBusy, setSourceBusy] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [watching, setWatching] = useState(false);
  const [notice, setNotice] = useState('');

  const refresh = useCallback(async (includeProfile = false) => {
    const [nextSummary, nextJobs, nextRuns] = await Promise.all([
      api<Summary>('/api/summary'),
      api<JobRow[]>(`/api/jobs?view=${view}&limit=100&offset=${page * 100}`),
      api<Run[]>('/api/runs'),
    ]);
    setSummary(nextSummary);
    setJobs(nextJobs);
    setRuns(nextRuns);
    const activeRuns = nextRuns.some((run) => run.state === 'queued' || run.state === 'running' || run.pending_assessments > 0);
    setWatching(activeRuns || nextJobs.some((job) => job.outcome === 'queued' || job.outcome === 'running'));
    if (includeProfile) {
      const nextProfile = await api<Profile>('/api/profile');
      setProfile(nextProfile);
      setLanguagesDraft(nextProfile.languages.join(', '));
    }
  }, [view, page]);

  useEffect(() => {
    void refresh().catch((reason: unknown) => setError(reason instanceof Error ? reason.message : 'Could not load Rolewatch'));
  }, [refresh]);

  useEffect(() => {
    if (!watching) return;
    const timer = window.setInterval(() => {
      void refresh().then(async () => {
        if (selected) {
          const detail = await api<JobDetail>(`/api/jobs/${selected.id}`);
          setSelected(detail);
        }
      }).catch((reason: unknown) => setError(reason instanceof Error ? reason.message : 'Could not refresh status'));
    }, 1800);
    return () => window.clearInterval(timer);
  }, [watching, refresh, selected]);

  useEffect(() => {
    if (screen !== 'coverage') return;
    void Promise.all([api<Source[]>('/api/sources'), api<Run[]>('/api/runs')])
      .then(([nextSources, nextRuns]) => { setSources(nextSources); setRuns(nextRuns); })
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : 'Could not load source coverage'));
  }, [screen]);

  useEffect(() => {
    if (screen !== 'profile' || profile) return;
    void api<Profile>('/api/profile').then((nextProfile) => {
      setProfile(nextProfile);
      setLanguagesDraft(nextProfile.languages.join(', '));
    })
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : 'Could not load profile'));
  }, [screen, profile]);

  async function openJob(id: string) {
    try {
      const [detail, related] = await Promise.all([
        api<JobDetail>(`/api/jobs/${id}`), api<JobRow[]>(`/api/jobs/${id}/similar`),
      ]);
      setSelected(detail);
      setSimilar(related);
      setScreen('jobs');
      setError('');
      if (window.matchMedia('(max-width: 760px)').matches) {
        window.requestAnimationFrame(() => document.querySelector('.jobdetail')?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
      }
      if (detail.outcome === 'queued' || detail.outcome === 'running') setWatching(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not open this role');
    }
  }

  async function run(kind: 'demo' | 'live') {
    setBusy(true);
    setError('');
    try {
      await send<{ id: string }>('/api/runs', 'POST', { kind });
      setNotice(kind === 'demo' ? 'Demo run queued' : 'Source scan queued');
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
      setNotice('Review saved; assessment is updating');
      setWatching(true);
      await refresh();
      await openJob(selected.id);
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not save review'); }
    finally { setBusy(false); }
  }

  async function retryAssessment() {
    if (!selected) return;
    setBusy(true);
    try {
      await api(`/api/jobs/${selected.id}/retry`, { method: 'POST' });
      setNotice('Assessment retry queued');
      setWatching(true);
      await refresh();
      await openJob(selected.id);
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not retry assessment'); }
    finally { setBusy(false); }
  }

  async function updateStatus(status: string) {
    if (!selected) return;
    setBusy(true);
    try {
      await send(`/api/jobs/${selected.id}/application`, 'PUT', { status });
      setSelected({ ...selected, status });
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

  async function addSource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSourceBusy(true);
    try {
      await send<Source>('/api/sources', 'POST', sourceForm);
      setSourceForm({ name: '', kind: 'ashby', url: '' });
      setSources(await api<Source[]>('/api/sources'));
      setNotice('Source added');
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not add source'); }
    finally { setSourceBusy(false); }
  }

  function setFact(index: number, field: keyof Fact, value: string) {
    if (!profile) return;
    const facts = profile.facts.map((fact, position) => position === index ? { ...fact, [field]: value } : fact);
    setProfile({ ...profile, facts });
  }

  const latestReceipts = new Map<string, SourceReceipt>();
  for (const run of [...runs].reverse()) for (const receipt of run.sources ?? []) latestReceipts.set(receipt.id, receipt);

  return <main>
    <header>
      <a className="brand" href="#" onClick={(event) => { event.preventDefault(); setScreen('jobs'); }}>rolewatch<span>●</span></a>
      <nav className="nav" aria-label="Main navigation">
        <button className={screen === 'jobs' ? 'navactive' : 'navbutton'} onClick={() => setScreen('jobs')}>Jobs</button>
        <button className={screen === 'coverage' ? 'navactive' : 'navbutton'} onClick={() => setScreen('coverage')}>Coverage</button>
        <button className={screen === 'profile' ? 'navactive' : 'navbutton'} onClick={() => setScreen('profile')}>Profile</button>
      </nav>
      <div className="top">
        <span className="live"><i />{summary?.mode || 'Connecting'}</span>
        <button disabled={busy} onClick={() => void run('demo')}>Demo run</button>
        <button className="quiet" disabled={busy} onClick={() => void run('live')}>Scan sources</button>
      </div>
    </header>

    {error && <div className="error" role="alert"><span>{error}</span><button className="quiet" onClick={() => { setError(''); void refresh(); }}>Retry</button></div>}
    {notice && <div className="notice" role="status">{notice}<button className="icon" aria-label="Dismiss message" onClick={() => setNotice('')}>×</button></div>}

    {screen === 'jobs' && <>
      <section className="hero compact-hero">
        <div><p className="eyebrow">JOB SEARCH</p><h1>Roles worth<br /><em>your attention.</em></h1></div>
        <div className="orb"><b>{summary?.matches ?? '—'}</b><span>in your inbox</span></div>
      </section>
      <section className="stats">
        {[['Matches', summary?.matches], ['Needs review', summary?.needs_review], ['Applications', summary?.applications], ['Sources', summary?.sources]].map(([label, count]) =>
          <div key={String(label)}><span>{label}</span><b>{count ?? '—'}</b></div>)}
      </section>
      <div className="workspace">
        <section>
          <div className="sectionhead"><div><p className="eyebrow">JOBS</p><h2>{view === 'inbox' ? 'Inbox' : view === 'applications' ? 'Applications' : 'All roles'}</h2></div>
            <select aria-label="Show jobs" value={view} onChange={(event) => { setView(event.target.value as View); setPage(0); }}>
              <option value="inbox">Inbox</option><option value="applications">Applications</option><option value="all">All roles</option>
            </select>
          </div>
          {jobs.length ? jobs.map((job) => <JobCard key={job.id} job={job} selected={selected?.id === job.id} onOpen={() => void openJob(job.id)} />) :
            <div className="empty"><h3>No roles in this view yet</h3><p>Run a demo or scan your configured sources.</p><button disabled={busy} onClick={() => void run('demo')}>Run demo</button></div>}
          {(page > 0 || jobs.length === 100) && <div className="pagination"><button className="quiet" disabled={page === 0} onClick={() => setPage((current) => current - 1)}>Previous</button><span>Page {page + 1}</span><button className="quiet" disabled={jobs.length < 100} onClick={() => setPage((current) => current + 1)}>Next</button></div>}
        </section>
        <aside className="jobdetail">
          {selected ? <JobPanel job={selected} similar={similar} busy={busy} onClose={() => setSelected(null)} onOpen={openJob}
            onReview={review} onRetry={retryAssessment} onStatus={updateStatus} /> :
            <div className="asideempty"><h3>Select a role</h3><p>See the complete posting, evidence and matching profile facts.</p></div>}
        </aside>
      </div>
    </>}

    {screen === 'coverage' && <Coverage sources={sources} runs={runs} receipts={latestReceipts} sourceForm={sourceForm} sourceBusy={sourceBusy}
      onSourceForm={setSourceForm} onAddSource={addSource} />}
    {screen === 'profile' && <ProfileEditor profile={profile} languagesDraft={languagesDraft} busy={busy} onSave={saveProfile} onChange={setProfile}
      onLanguages={setLanguagesDraft} onFact={setFact}
      onAddFact={() => profile && setProfile({ ...profile, facts: [...profile.facts, { id: `fact-${Date.now()}`, text: '' }] })}
      onRemoveFact={(index) => profile && setProfile({ ...profile, facts: profile.facts.filter((_, position) => position !== index) })} />}
    <footer>Rolewatch <span>Evidence-led job search</span></footer>
  </main>;
}

function JobCard({ job, selected, onOpen }: { job: JobRow; selected: boolean; onOpen: () => void }) {
  return <button className={`job ${selected ? 'chosen' : ''}`} onClick={onOpen}>
    <div className="jobtop"><span>{job.company}</span><span className={`tag ${job.review_pending ? 'review' : ''}`}>{job.review_pending ? 'Needs review' : job.status}</span></div>
    <h3>{job.title}</h3><div className="jobmeta"><span>{job.location || 'Location unknown'}</span><span>{job.salary || 'Pay undisclosed'}</span></div>
    <p>{job.reason || job.outcome}</p>
  </button>;
}

function JobPanel({ job, similar, busy, onClose, onOpen, onReview, onRetry, onStatus }: {
  job: JobDetail; similar: JobRow[]; busy: boolean; onClose: () => void; onOpen: (id: string) => Promise<void>;
  onReview: (decision: 'accept' | 'decline') => Promise<void>; onRetry: () => Promise<void>; onStatus: (status: string) => Promise<void>;
}) {
  const factNames = new Map(job.profile_facts.map((fact) => [fact.id, fact.text]));
  return <>
    <div className="detailhead"><p className="eyebrow">ROLE DETAILS</p><button className="icon mobile-close" aria-label="Close details" onClick={onClose}>×</button></div>
    <p className="company">{job.company}</p><h2>{job.title}</h2>
    <p className="jobmeta">{job.location || 'Location unknown'} · {job.salary || 'Pay undisclosed'}</p>
    <a className="source" href={job.url} target="_blank" rel="noreferrer">Open job posting ↗</a>
    <p className="outcome">Assessment: <strong>{job.outcome}</strong>{job.reason ? ` · ${job.reason}` : ''}</p>
    {job.review_question && <div className="uncertain"><b>Question for you</b><p>{job.review_question}</p></div>}
    {job.uncertainties.length > 0 && <div className="uncertain"><b>Unconfirmed</b>{job.uncertainties.map((item, index) => <p key={index}>{item}</p>)}</div>}
    {job.evidence.length > 0 && <><h3>Evidence from the posting</h3>{job.evidence.map((item, index) => <blockquote key={`${index}-${item.quote}`}>
      <p>“{item.quote}”</p>{item.fact_ids.length > 0 && <small>Matches: {item.fact_ids.map((id) => factNames.get(id) || id).join(' · ')}</small>}
    </blockquote>)}</>}
    {job.profile_facts.length > 0 && <><h3>Profile facts considered</h3>{job.profile_facts.map((fact) => <p className="fact" key={fact.id}>{fact.text}</p>)}</>}
    {job.verification && <details className="posting"><summary>Blind verification</summary>
      <p>{job.verification.reason}</p>{job.verification.evidence.map((item, index) => <blockquote key={index}>
        <p>“{item.quote}”</p>
        {item.fact_ids.length > 0 && <small>{item.fact_ids.map((id) => factNames.get(id) || id).join(' · ')}</small>}
      </blockquote>)}
    </details>}
    <details className="posting"><summary>Full job description</summary><p className="description">{job.description}</p></details>
    {job.review_pending ? <div className="actions"><button disabled={busy} onClick={() => void onReview('accept')}>Accept match</button><button className="quiet" disabled={busy} onClick={() => void onReview('decline')}>Decline</button></div> :
      job.outcome === 'error' ? <button className="retry-assessment" disabled={busy} onClick={() => void onRetry()}>Retry assessment</button> : null}
    <label className="status">Job status<select value={job.status || 'Not applied yet'} disabled={busy} onChange={(event) => void onStatus(event.target.value)}>
      {STATUSES.map((status) => <option key={status}>{status}</option>)}
    </select></label>
    {similar.length > 0 && <section className="similar"><h3>Similar roles</h3>{similar.map((item) => <button className="similar-row" key={item.id} onClick={() => void onOpen(item.id)}>
      <strong>{item.title}</strong><span>{item.company}</span>
    </button>)}</section>}
  </>;
}

function Coverage({ sources, runs, receipts, sourceForm, sourceBusy, onSourceForm, onAddSource }: {
  sources: Source[]; runs: Run[]; receipts: Map<string, SourceReceipt>;
  sourceForm: { name: string; kind: string; url: string }; sourceBusy: boolean;
  onSourceForm: (form: { name: string; kind: string; url: string }) => void;
  onAddSource: (event: FormEvent<HTMLFormElement>) => Promise<void>;
}) {
  return <section className="page-section">
    <p className="eyebrow">SOURCE COVERAGE</p><h1>Coverage</h1>
    <p className="section-intro">Collection status and assessment backlog from recent runs.</p>
    <div className="coverage-summary"><div><span>Pending assessments</span><b>{runs[0]?.pending_assessments ?? 0}</b></div><div><span>Waiting for review</span><b>{runs[0]?.waiting_for_review ?? 0}</b></div><div><span>Assessment errors</span><b>{runs[0]?.failed_assessments ?? 0}</b></div></div>
    <h2>Sources</h2>
    {sources.length ? <div className="table-wrap"><table><thead><tr><th>Source</th><th>Enabled</th><th>Latest collection</th><th>Openings</th><th>Result</th></tr></thead>
      <tbody>{sources.map((source) => { const receipt = receipts.get(source.id); return <tr key={source.id}>
        <td><a href={source.url} target="_blank" rel="noreferrer">{source.name} ↗</a><small>{source.kind}</small></td>
        <td>{source.enabled ? 'Yes' : 'No'}</td><td>{receipt?.state || 'Not scanned yet'}</td><td>{receipt?.seen ?? '—'}</td><td>{receipt?.error || '—'}</td>
      </tr>; })}</tbody></table></div> : <p className="empty-inline">No sources configured.</p>}
    <details className="source-add"><summary>Add an ATS board</summary><form onSubmit={(event) => void onAddSource(event)}>
      <label>Company or board name<input required maxLength={120} value={sourceForm.name} onChange={(event) => onSourceForm({ ...sourceForm, name: event.target.value })} /></label>
      <label>ATS<select value={sourceForm.kind} onChange={(event) => onSourceForm({ ...sourceForm, kind: event.target.value })}><option value="ashby">Ashby</option><option value="greenhouse">Greenhouse</option><option value="lever">Lever</option></select></label>
      <label>Board URL<input required type="url" value={sourceForm.url} onChange={(event) => onSourceForm({ ...sourceForm, url: event.target.value })} /></label>
      <button disabled={sourceBusy}>Add source</button>
    </form></details>
    <h2>Recent runs</h2>
    {runs.length ? <div className="run-list">{runs.map((run) => <details className="run-card" key={run.id} open={run.state === 'running' || run.state === 'queued'}>
      <summary><strong>{run.kind === 'demo' ? 'Demo' : 'Live scan'}</strong><span>{run.state}</span><span>{displayDate(run.finished_at || run.created_at)}</span></summary>
      <div className="run-metrics"><span>{run.seen} openings</span><span>{run.new_versions} new or changed</span><span>{run.pending_assessments} pending</span><span>{run.waiting_for_review} waiting for review</span><span>{run.failed_assessments} assessment errors</span><span>{run.model_calls} model calls</span><span>{run.input_tokens + run.output_tokens} chat tokens</span></div>
      {run.error && <p className="run-error">{run.error}</p>}
      {run.sources?.map((receipt) => <p className="receipt" key={`${run.id}-${receipt.id}`}><strong>{receipt.name}</strong> · {receipt.state} · {receipt.seen} openings{receipt.error ? ` · ${receipt.error}` : ''}</p>)}
    </details>)}</div> : <p className="empty-inline">No runs yet.</p>}
  </section>;
}

function ProfileEditor({ profile, languagesDraft, busy, onSave, onChange, onLanguages, onFact, onAddFact, onRemoveFact }: {
  profile: Profile | null; languagesDraft: string; busy: boolean; onSave: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  onChange: (profile: Profile) => void; onFact: (index: number, field: keyof Fact, value: string) => void;
  onLanguages: (value: string) => void;
  onAddFact: () => void; onRemoveFact: (index: number) => void;
}) {
  if (!profile) return <section className="page-section"><p>Loading profile…</p></section>;
  return <section className="page-section profile-page">
    <p className="eyebrow">MATCHING PROFILE</p><h1>Your profile</h1>
    <p className="section-intro">Facts here are used to assess role fit and explain each match.</p>
    <form onSubmit={(event) => void onSave(event)}>
      <div className="profile-fields">
        <label>Country<input value={profile.country} readOnly /></label>
        <label>Languages<input value={languagesDraft} onChange={(event) => onLanguages(event.target.value)} /></label>
        <label>Salary reference ($/year)<input type="number" min="1" value={profile.salary_reference} onChange={(event) => onChange({ ...profile, salary_reference: Number(event.target.value) })} /></label>
        <label>Preferred salary ($/year)<input type="number" min="1" value={profile.salary_preferred} onChange={(event) => onChange({ ...profile, salary_preferred: Number(event.target.value) })} /></label>
      </div>
      <div className="sectionhead profile-facts-head"><div><h2>Experience facts</h2><p>Short, concrete facts help ground assessments.</p></div><button className="quiet" type="button" onClick={onAddFact}>Add fact</button></div>
      <div className="fact-editor">{profile.facts.map((fact, index) => <div className="fact-edit-row" key={fact.id}>
        <label>Fact text<input value={fact.text} onChange={(event) => onFact(index, 'text', event.target.value)} required minLength={5} /></label>
        <label>Fact ID<input value={fact.id} onChange={(event) => onFact(index, 'id', event.target.value)} required /></label>
        <button className="icon" type="button" aria-label={`Remove fact ${index + 1}`} onClick={() => onRemoveFact(index)}>×</button>
      </div>)}</div>
      <button disabled={busy} type="submit">Save profile</button>
    </form>
  </section>;
}
