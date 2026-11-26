'use client';
import type { Evidence, FeedbackEntry, JobDetail, JobFacetOption, JobRow, Run } from './types';
import { STATUSES } from './types';
import { api, displayDate } from './api-client';
import { useEffect, useRef, useState } from 'react';

const facetLabel = (value: string) => value === 'Decided not to apply' ? 'Skipped' : value;

function screeningLabel(outcome: string) {
  return outcome === 'deferred' ? 'Deferred' : 'Screened out';
}

export function JobFacet({ label, options, selected, onChange, searchable = false }: {
  label: string; options: JobFacetOption[]; selected: string[];
  onChange: (values: string[]) => void; searchable?: boolean;
}) {
  const [search, setSearch] = useState('');
  const missing = selected.filter((value) => !options.some((option) => option.value === value));
  const choices = [...options, ...missing.map((value) => ({ value, count: 0 }))]
    .filter(({ value }) => facetLabel(value).toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  return <details className="job-facet" name="job-facets"
    onToggle={(event) => { if (!event.currentTarget.open) setSearch(''); }}
    onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
    }}
    onKeyDown={(event) => {
      if (event.key === 'Escape') {
        event.currentTarget.open = false;
        event.currentTarget.querySelector('summary')?.focus();
      }
    }}>
    <summary aria-label={label + (selected.length ? `, ${selected.length} selected` : '')}>
      <span>{label}{selected.length > 0 && <span className="facet-selected"> {selected.length}</span>}</span>
    </summary>
    <div className="facet-menu">
      {searchable && <input type="search" aria-label={`Search ${label.toLowerCase()} options`} placeholder="Search options"
        value={search} onChange={(event) => setSearch(event.currentTarget.value)} />}
      <div className="facet-options">
        {choices.length ? choices.map(({ value, count }) => <label key={value}>
          <input type="checkbox" checked={selected.includes(value)} disabled={count === 0 && !selected.includes(value)}
            onChange={(event) => onChange(event.currentTarget.checked ? [...selected, value] : selected.filter((item) => item !== value))} />
          <span>{facetLabel(value)}</span><span className="facet-count">{count}</span>
        </label>) : <p>No options</p>}
      </div>
    </div>
  </details>;
}

function JobDate({ job }: { job: JobRow }) {
  const date = job.status_changed_at || job.posted_at || job.found_at;
  if (!date) return null;
  const label = job.status_changed_at ? 'Status updated' : job.posted_at ? 'Posted' : 'Found';
  return <time dateTime={date}>{label} {new Date(date).toLocaleDateString(undefined, {
    month: 'short', day: 'numeric', year: 'numeric',
  })}</time>;
}

function StatusBadge({ job }: { job: JobRow }) {
  const label = job.screened_out ? screeningLabel(job.outcome) : job.status !== 'Not applied yet' ? facetLabel(job.status) :
    job.restored ? 'Restored' : job.review_pending ? 'Needs review' : 'Ready to review';
  return <span className={`tag ${label.toLowerCase().replaceAll(' ', '-')}`}>{label}</span>;
}

export function JobCard({ job, selected, onOpen }: { job: JobRow; selected: boolean; onOpen: () => void }) {
  const unacted = job.status === 'Not applied yet';
  const needsReview = unacted && job.review_pending;
  return <button className={`job ${selected ? 'chosen' : ''}`} onClick={onOpen}>
    <div className="jobtop"><span>{job.company}</span><StatusBadge job={job} /></div>
    <h3>{job.title}</h3><div className="jobmeta"><span>{job.location || 'Location unknown'}</span><span>{job.salary || 'Pay undisclosed'}</span><JobDate job={job} /></div>
    {unacted && !needsReview && job.reason && <p>{job.reason}</p>}
    {!unacted && job.next_action && <small className="job-activity">Next action · {job.next_action}</small>}
  </button>;
}

export function RunProgress({ run, earlierPending }: { run: Run; earlierPending: number }) {
  const phases = { queued: 'Queued', collecting: 'Collecting openings', screening: 'Screening', ready: 'Ready', partial: 'Partial results', error: 'Search failed' };
  const linkStates: Record<string, string> = {
    pending: 'Waiting for verification', verified: 'Verified', known: 'Already tracked',
    not_listed: 'Opening unavailable', unverified: 'Could not verify',
    board_unavailable: 'Source unavailable', excluded: 'Excluded by search settings',
  };
  const processed = run.new_versions - run.pending_assessments;
  const startedScreening = run.phase !== 'queued' && run.phase !== 'collecting' && run.new_versions > 0;
  return <section className="run-progress" aria-label="Search progress">
    <div className="run-progress-head"><strong>{displayDate(run.created_at)}</strong><span aria-live="polite">{phases[run.phase]}{run.finished_at && ` · ${displayDate(run.finished_at)}`}</span></div>
    <p className="search-outcomes">{run.matches} {run.matches === 1 ? 'match' : 'matches'} · {run.waiting_for_review} need review</p>
    {earlierPending > 0 && <p className="search-outcomes">{earlierPending} jobs still screening from earlier searches</p>}
    {startedScreening && <label className="screening-progress">
      <span>{processed} of {run.new_versions} processed</span>
      <progress max={run.new_versions} value={processed} />
    </label>}
    <details className="run-details">
      <summary>Run details</summary>
      {run.current_assessment && <p>Screening {run.current_assessment.title} at {run.current_assessment.company}</p>}
      <dl>
        <div><dt>Started</dt><dd>{displayDate(run.created_at)}</dd></div>
        <div><dt>Source checks</dt><dd>{run.source_checks}</dd></div>
        {run.postings && <>
          <div><dt>New postings</dt><dd>{run.postings.new ?? 0}</dd></div>
          <div><dt>Rechecks</dt><dd>{run.postings.updated ?? 0}</dd></div>
          <div><dt>Assessments reused</dt><dd>{run.postings.reused ?? 0}</dd></div>
        </>}
        {run.failed_assessments > 0 && <div><dt>Jobs we couldn't check</dt><dd>{run.failed_assessments}</dd></div>}
        {run.source_failures.length > 0 && <div><dt>Sources unavailable</dt><dd>{run.source_failures.length}</dd></div>}
      </dl>
      {!!run.link_results?.length && <ul className="run-link-results" aria-label="Posting links">
        {run.link_results.map(({ url, state, error }) => <li key={url}>
          <a href={url} target="_blank" rel="noopener noreferrer">{url}</a>
          <div>{linkStates[state] ?? state}</div>
          {error && <div>{error}</div>}
        </li>)}
      </ul>}
      {run.source_failures.length > 0 && <ul>{run.source_failures.map(({ name, error }) =>
        <li key={`${name}:${error}`}>{name} — {error}</li>)}</ul>}
    </details>
  </section>;
}

function ScreeningDecision({ title, reason, stage, evidence }: {
  title: string; reason: string; stage: string | null; evidence: Evidence[];
}) {
  const stages: Record<string, string> = {
    geography: 'Location eligibility', eligibility: 'Eligibility rules', assessment: 'Fit assessment',
    verification: 'Independent verification',
  };
  return <section className="screening-decision">
    <h3>{title}</h3>
    {stage && <small>{stages[stage] ?? stage}</small>}
    {reason && <p>{reason}</p>}
    {evidence.map((item, index) => <blockquote key={index}>{item.quote}</blockquote>)}
  </section>;
}

const skipReasons = {
  'Where you can work': {
    'location-requirements': "I can't work from my location",
    'local-employer': 'I want an employer based outside my country',
  },
  Pay: {
    'below-minimum': 'The pay is below my minimum',
  },
  'Type of work': {
    'job-title': "This isn't a job title I'm looking for",
    'desired-duties': "The main duties don't include the work I listed in my search brief",
    'excluded-duties': 'The main duty is on my list of work to avoid',
  },
  Requirements: {
    'missing-skills': "I don't have the required skills",
    'years-required': 'The job requires more years of experience than I have',
    'required-language': "I don't speak a required language",
  },
  Other: {
    duplicate: 'Job is a duplicate',
  },
};

const restoreReasons = {
  eligible: 'I can work from my location', 'pay-acceptable': 'The compensation works for me',
  'work-relevant': 'The work is relevant to me', 'skills-sufficient': 'My experience is a good fit',
  'want-to-consider': "I'd like to consider this role", 'changed-mind': 'I changed my mind',
};

// Keep earlier decisions readable without assigning them a more specific reason.
const reasonLabels: Record<string, string> = Object.assign({
  location: "The location or office attendance didn't work for me", compensation: 'Compensation did not meet my needs',
  'work-mismatch': 'Work did not match my preferences', 'skill-gap': 'Required experience I did not have',
  'prefer-not': 'Preferred not to apply', 'eligibility-error': 'Incorrect location or eligibility',
  'country-restriction': "This job doesn't allow remote work from my country",
  'office-required': 'This job requires full-time office attendance',
  'hybrid-required': 'This job is hybrid and requires some days in the office',
  'work-authorization': "I don't have the required work authorization",
  'location-error': 'Rolewatch shows the wrong job location',
  'pay-undisclosed': "The posting doesn't list the pay",
  'pay-error': 'Rolewatch shows the wrong pay',
}, ...Object.values(skipReasons), restoreReasons);

export function ScreeningFeedback() {
  const [entries, setEntries] = useState<FeedbackEntry[] | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    const load = () => api<{ entries: FeedbackEntry[] }>('screening-feedback')
      .then(data => { if (active) { setEntries(data.entries); setError(''); } })
      .catch(e => { if (active) setError(e.message); });
    void load();
    window.addEventListener('focus', load);
    return () => { active = false; window.removeEventListener('focus', load); };
  }, []);
  if (error) return <p role="alert">{error}</p>;
  if (!entries) return <p role="status">Loading feedback…</p>;
  if (!entries.length) return <p>No reasons added yet. Reasons you add when skipping or restoring a role will appear here.</p>;
  return <div className="feedback-summary"><p>{entries.length} recorded {entries.length === 1 ? 'reason' : 'reasons'}.</p>
    {entries.map((entry) => <section className="screening-decision" key={entry.id}>
      <strong>{entry.title} · {entry.company}</strong>
      <p>{entry.action === 'skip' ? 'Skipped' : entry.source === 'screened' ? 'Restored screened role' : 'Restored skipped role'} · {reasonLabels[entry.reason] || entry.reason}</p>
      {entry.evidence.reason && <p>Decision evidence: {entry.evidence.reason}</p>}
      {entry.evidence.evidence?.map((item, index) => <blockquote key={index}>{item.quote}</blockquote>)}
    </section>)}
  </div>;
}

function reasonOptions(options: Record<string, string>) {
  return Object.entries(options).map(([value, label]) => <option key={value} value={value}>{label}</option>);
}

export function JobPanel({ job, busy, onClose, onKeep, onRestore, onSkip, onApplication }: {
  job: JobDetail; busy: boolean; onClose: () => void;
  onKeep: () => Promise<void>;
  onRestore: (reason: string, id: string, version: string, status: string) => Promise<void>;
  onSkip: (reason: string, id: string, version: string, status: string) => Promise<void>;
  onApplication: (status: string) => Promise<void>;
}) {
  const [pending, setPending] = useState<{action: 'skip' | 'restore'; id: string; version: string; status: string; title: string; company: string} | null>(null);
  const [reason, setReason] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (pending && dialog.current && !dialog.current.open) dialog.current.showModal(); }, [pending]);
  useEffect(() => { setPending(null); }, [job.id, job.version]);
  const prompt = (action: 'skip' | 'restore') => { setReason(''); setPending({ action, id: job.id, version: job.version, status: job.status, title: job.title, company: job.company }); };
  const factNames = new Map(job.profile_facts.map((fact) => [fact.id, fact.text]));
  const unacted = job.status === 'Not applied yet';
  // Some imported jobs only have a saved application form.
  const hasPosting = job.url && !/\/(?:apply|application|job\/apply\/\d+)\/?(?:[?#].*)?$/i.test(job.url);
  const evidence = job.evidence.filter((item) => item.fact_ids.some((id) => factNames.has(id)));
  const needsReview = unacted && job.review_pending;
  const original = job.restored_screening;
  return <>
    {pending && pending.id === job.id && pending.version === job.version && <dialog ref={dialog} aria-labelledby="decision-title" className="feedback-dialog" onCancel={(event) => { event.preventDefault(); setPending(null); }}>
      <form onSubmit={(event) => { event.preventDefault(); const decision = pending; setPending(null); void (decision.action === 'skip' ? onSkip(reason, decision.id, decision.version, decision.status) : onRestore(reason, decision.id, decision.version, decision.status)); }}>
        <h2 id="decision-title">{pending.action === 'skip' ? 'Skip this role?' : 'Restore this role?'}</h2>
        <p>{pending.title} at {pending.company}</p><label>Reason (optional)<select value={reason} onChange={(event) => setReason(event.target.value)}>
          <option value="">No reason</option>
          {pending.action === 'skip' ? Object.entries(skipReasons).map(([group, options]) =>
            <optgroup key={group} label={group}>{reasonOptions(options)}</optgroup>) : reasonOptions(restoreReasons)}
        </select></label><div className="application-actions"><button type="button" onClick={() => setPending(null)}>Cancel</button>
        <button type="submit" disabled={busy}>{pending.action === 'skip' ? 'Skip role' : 'Restore to inbox'}</button></div>
      </form></dialog>}
    <div className="detailhead"><span className="company">{job.company}</span><StatusBadge job={job} /><button className="icon mobile-close" aria-label="Close details" onClick={onClose}>×</button></div>
    <h2>{job.title}</h2>
    <p className="jobmeta"><span>{job.location || 'Location unknown'}</span><span>{job.salary || 'Pay undisclosed'}</span><JobDate job={job} /></p>
    {job.screened_out && <ScreeningDecision title={screeningLabel(job.outcome)} reason={job.reason}
      stage={job.screening_stage} evidence={job.evidence} />}
    {original?.restored_from === 'skipped' && !job.has_live_source && <p className="uncertain">Restored from your history. The current availability of this posting is unconfirmed.</p>}
    {original?.restored_from === 'skipped' && !job.has_current_assessment && <p>This posting has no saved assessment.</p>}
    {original?.outcome && <details className="posting"><summary>Original screening before restore</summary>
      <ScreeningDecision title={screeningLabel(original.outcome)} reason={original.reason}
        stage={original.screening_stage} evidence={original.evidence} /></details>}
    <div className="application-actions" aria-label="Application actions">
      {(job.screened_out || job.status === 'Decided not to apply') && <><button disabled={busy} onClick={() => void onRestore('', job.id, job.version, job.status)}>Restore to inbox</button>
        <button className="quiet" disabled={busy} onClick={() => prompt('restore')}>Restore with reason</button></>}
      {hasPosting && <a className="button-link" href={job.url} target="_blank" rel="noreferrer">View job description ↗</a>}
      {unacted && !job.screened_out && <>
        <button className="quiet" disabled={busy} onClick={() => void onApplication('Submitted')}>Mark applied</button>
        <button className="quiet" disabled={busy}
          onClick={() => prompt('skip')}>Skip</button>
      </>}
    </div>
    <label className="status">Job status<select value={job.status} disabled={busy}
      onChange={(event) => { if (event.target.value === 'Decided not to apply') prompt('skip');
        else if (job.status === 'Decided not to apply' && event.target.value === 'Not applied yet') prompt('restore');
        else void onApplication(event.target.value); }}>
      {STATUSES.map((status) => <option key={status}>{status}</option>)}
    </select></label>
    {unacted && !needsReview && !job.screened_out && original?.version !== job.version && job.reason && <section className="outcome"><h3>Why this role matched</h3><p>{job.reason}</p></section>}
    {needsReview && job.review_question && <div className="uncertain"><b>Before applying</b><p>{job.review_question}</p>
      <button className="quiet" disabled={busy} onClick={() => void onKeep()}>Keep job</button>
    </div>}
    {unacted && job.uncertainties.length > 0 && <details className="posting"><summary>Things to confirm</summary>
      {job.uncertainties.map((item, index) => <p key={index}>{item}</p>)}
    </details>}
    {unacted && !job.screened_out && evidence.length > 0 && <details className="posting"><summary>Relevant experience</summary>{evidence.map((item, index) => <blockquote key={`${index}-${item.quote}`}>
      <p>“{item.quote}”</p><small>{item.fact_ids.map((id) => factNames.get(id)).filter(Boolean).join(' · ')}</small>
    </blockquote>)}</details>}
    <details className="posting" open><summary>Location and compensation</summary>
      <dl className="posting-facts"><dt>Work location</dt><dd>{job.location_evidence || job.location || 'Not disclosed'}</dd>
        <dt>Published compensation</dt><dd>{job.salary || 'Not disclosed'}</dd>
        {job.hq_evidence && <><dt>Employer headquarters</dt><dd>{job.hq_evidence}</dd></>}
      </dl>
    </details>
    {job.description && <details className="posting"><summary>Full job description</summary><p className="description">{job.description}</p></details>}
  </>;
}
