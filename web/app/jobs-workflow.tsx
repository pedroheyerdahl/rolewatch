'use client';
import type { Evidence, JobDetail, JobFacetOption, JobRow, Run } from './types';
import { STATUSES } from './types';
import { displayDate } from './api-client';
import { useState } from 'react';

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

export function JobCard({ job, selected, onOpen }: { job: JobRow; selected: boolean; onOpen: () => void }) {
  const unacted = job.status === 'Not applied yet';
  const needsReview = unacted && job.review_pending;
  let badge = needsReview ? 'Needs review' : job.status;
  if (job.screened_out) badge = screeningLabel(job.outcome);
  else if (unacted && job.restored) badge = 'Restored';
  return <button className={`job ${selected ? 'chosen' : ''}`} onClick={onOpen}>
    <div className="jobtop"><span>{job.company}</span><span className={`tag ${needsReview ? 'review' : ''}`}>{badge}</span></div>
    <h3>{job.title}</h3><div className="jobmeta"><span>{job.location || 'Location unknown'}</span><span>{job.salary || 'Pay undisclosed'}</span><JobDate job={job} /></div>
    {unacted && !needsReview && job.reason && <p>{job.reason}</p>}
    {!unacted && job.next_action && <small className="job-activity">Next action · {job.next_action}</small>}
  </button>;
}

export function RunProgress({ run, earlierPending }: { run: Run; earlierPending: number }) {
  const phases = { queued: 'Queued', collecting: 'Collecting openings', screening: 'Screening', ready: 'Ready', partial: 'Partial results', error: 'Search failed' };
  const processed = run.new_versions - run.pending_assessments;
  const startedScreening = run.phase !== 'queued' && run.phase !== 'collecting' && run.new_versions > 0;
  return <section className="run-progress" aria-label="Latest search progress">
    <div className="run-progress-head"><strong>Latest search</strong><span aria-live="polite">{phases[run.phase]}{run.finished_at && ` · ${displayDate(run.finished_at)}`}</span></div>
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

export function JobPanel({ job, busy, onClose, onReview, onRestore, onApplication }: {
  job: JobDetail; busy: boolean; onClose: () => void;
  onReview: (decision: 'accept' | 'decline') => Promise<void>;
  onRestore: () => Promise<void>;
  onApplication: (status: string) => Promise<void>;
}) {
  const factNames = new Map(job.profile_facts.map((fact) => [fact.id, fact.text]));
  const unacted = job.status === 'Not applied yet';
  const applying = unacted ? job.application_url || job.url : job.url || job.application_url;
  const evidence = job.evidence.filter((item) => item.fact_ids.some((id) => factNames.has(id)));
  const needsReview = unacted && job.review_pending;
  const original = job.restored_screening;
  return <>
    <div className="detailhead"><p className="eyebrow">ROLE DETAILS</p><button className="icon mobile-close" aria-label="Close details" onClick={onClose}>×</button></div>
    <p className="company">{job.company}</p><h2>{job.title}</h2>
    <p className="jobmeta"><span>{job.location || 'Location unknown'}</span><span>{job.salary || 'Pay undisclosed'}</span><JobDate job={job} /></p>
    {job.screened_out && <ScreeningDecision title={screeningLabel(job.outcome)} reason={job.reason}
      stage={job.screening_stage} evidence={job.evidence} />}
    {original && <details className="posting"><summary>Original screening before restore</summary>
      <ScreeningDecision title={screeningLabel(original.outcome)} reason={original.reason}
        stage={original.screening_stage} evidence={original.evidence} /></details>}
    <div className="application-actions" aria-label="Application actions">
      {job.screened_out && <button disabled={busy} onClick={() => void onRestore()}>Restore to review</button>}
      {applying && <a className="button-link" href={applying} target="_blank" rel="noreferrer">{applying === job.application_url ? 'Open application' : 'Open posting'} ↗</a>}
      {unacted && <>
        <button disabled={busy} onClick={() => void onApplication('Submitted')}>Mark submitted</button>
        <button className="quiet" disabled={busy}
          onClick={() => void (needsReview ? onReview('decline') : onApplication('Decided not to apply'))}>Skip</button>
      </>}
    </div>
    <label className="status">Job status<select value={job.status} disabled={busy}
      onChange={(event) => void onApplication(event.target.value)}>
      {STATUSES.map((status) => <option key={status}>{status}</option>)}
    </select></label>
    {unacted && !needsReview && !job.screened_out && original?.version !== job.version && job.reason && <p className="outcome">{job.reason}</p>}
    {needsReview && job.review_question && <div className="uncertain"><b>Before applying</b><p>{job.review_question}</p>
      <button className="quiet" disabled={busy} onClick={() => void onReview('accept')}>Keep job</button>
    </div>}
    {unacted && job.uncertainties.length > 0 && <details className="posting"><summary>Things to confirm</summary>
      {job.uncertainties.map((item, index) => <p key={index}>{item}</p>)}
    </details>}
    {unacted && !job.screened_out && evidence.length > 0 && <details className="posting"><summary>Relevant experience</summary>{evidence.map((item, index) => <blockquote key={`${index}-${item.quote}`}>
      <p>“{item.quote}”</p><small>{item.fact_ids.map((id) => factNames.get(id)).filter(Boolean).join(' · ')}</small>
    </blockquote>)}</details>}
    {job.description && <details className="posting"><summary>Full job description</summary><p className="description">{job.description}</p></details>}
  </>;
}
