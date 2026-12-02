'use client';
import type { Evidence, FeedbackEntry, JobDetail, JobFacetOption, JobRow, Run } from './types';
import { STATUSES } from './types';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, displayDate } from './api-client';
import { WorkspaceLink } from './workspace-link';
import { useEffect, useRef, useState } from 'react';

const facetLabel = (value: string) => value === 'Decided not to apply' ? 'Skipped' : value;

export function JobFacet({ label, options, selected, onChange, searchable = false }: {
  label: string; options?: JobFacetOption[]; selected: string[];
  onChange: (values: string[]) => void; searchable?: boolean;
}) {
  const [search, setSearch] = useState('');
  const missing = selected.filter((value) => !options?.some((option) => option.value === value));
  const choices = [...(options ?? []), ...missing.map((value) => ({ value, count: 0 }))]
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
      <span>{label}{selected.length > 0 && <span> {selected.length}</span>}</span>
    </summary>
    <div className="facet-menu">
      {searchable && <input type="search" aria-label={`Search ${label.toLowerCase()} options`} placeholder="Search options"
        value={search} onChange={(event) => setSearch(event.currentTarget.value)} />}
      <div className="facet-options">
        {choices.length ? choices.map(({ value, count }) => <label key={value}>
          <input type="checkbox" checked={selected.includes(value)} disabled={count === 0 && !selected.includes(value)}
            onChange={(event) => onChange(event.currentTarget.checked ? [...selected, value] : selected.filter((item) => item !== value))} />
          <span>{facetLabel(value)}</span>{options && <span className="facet-count">{count}</span>}
        </label>) : <p>{options ? 'No options' : 'Loading options…'}</p>}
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
  const label = job.screened_out ? 'Screened out' : job.status !== 'Not applied yet' ? facetLabel(job.status) :
    job.restored ? 'Restored' : job.review_pending ? 'Needs review' : 'Ready to review';
  return <span className={`tag ${label.toLowerCase().replaceAll(' ', '-')}`}>{label}</span>;
}

const fitLabels = {
  role: { target: 'Matches brief', other: 'Outside brief', unclear: 'Unclear' },
  requirements: { met: 'Met', gaps: 'Some gaps', unknown: 'Unconfirmed', conflict: 'Conflict' },
  location: { eligible: 'Eligible', excluded: 'Ineligible', unknown: 'Unconfirmed' },
  pay: { at_or_above_minimum: 'Cap meets minimum', below_minimum: 'Below minimum', unknown: 'Unconfirmed' },
};

function JobFit({ job }: { job: JobRow }) {
  const { fit, outcome } = job;
  if (!fit) return null;
  return <div className="job-fit">
    {outcome === 'strong' && <strong>Strong fit</strong>}
    {outcome === 'plausible' && <strong>Plausible fit</strong>}
    <span>Role · {fitLabels.role[fit.role]}</span>
    <span>Requirements · {fitLabels.requirements[fit.requirements]}</span>
    <span>Location · {fitLabels.location[fit.location]}</span>
    <span>Pay · {fitLabels.pay[fit.pay]}</span>
  </div>;
}

export function JobCard({ job, selected, onOpen }: { job: JobRow; selected: boolean; onOpen: () => void }) {
  const unacted = job.status === 'Not applied yet';
  const needsReview = unacted && job.review_pending;
  return <button className={`job ${selected ? 'chosen' : ''}`} aria-pressed={selected} onClick={onOpen}>
    <div className="jobtop"><span>{job.company}</span><StatusBadge job={job} /></div>
    <h3>{job.title}</h3><div className="jobmeta"><span>{job.location || 'Location unknown'}</span><span>{job.salary || 'Pay undisclosed'}</span><JobDate job={job} /></div>
    {unacted && <JobFit job={job} />}
    {unacted && !needsReview && job.reason && <p>{job.reason}</p>}
    {!unacted && job.next_action && <small className="job-activity">Next action · {job.next_action}</small>}
  </button>;
}

const sourceFailureLabels = {
  rate_limited: 'temporarily unavailable', blocked: 'blocked', unavailable: 'no longer available',
  temporarily_unavailable: 'temporarily unavailable', failed: 'failed',
};

export function RunProgress({ run, earlierPending }: { run: Run; earlierPending: number }) {
  const phases = { queued: 'Queued', collecting: 'Collecting openings', screening: 'Screening', ready: 'Ready', partial: 'Completed with issues', error: 'Search failed' };
  const linkStates: Record<string, string> = {
    pending: 'Waiting for verification', verified: 'Verified', known: 'Already tracked',
    not_listed: 'Opening unavailable', unverified: 'Could not verify',
    board_unavailable: 'Source unavailable', excluded: 'Excluded by search settings',
  };
  const processed = run.new_versions - run.pending_assessments;
  const startedScreening = run.phase !== 'queued' && run.phase !== 'collecting' && run.new_versions > 0;
  const sourceFailures = run.source_failures.filter(source =>
    source.category !== 'rate_limited' || run.phase === 'partial' || run.phase === 'error');
  const technicalFailures = sourceFailures.filter(source => source.category !== 'rate_limited');
  const failures = new Map<string, Run['source_failures']>();
  for (const source of sourceFailures) {
    const label = sourceFailureLabels[source.category] ?? sourceFailureLabels.failed;
    const group = failures.get(label);
    if (group) group.push(source);
    else failures.set(label, [source]);
  }
  const finishedSearch = run.kind === 'search' && (run.phase === 'ready' || run.phase === 'partial');
  const hasResults = run.matches > 0 || run.waiting_for_review > 0;
  return <section className="run-progress" aria-label="Search progress">
    <div className="run-progress-head"><strong>{displayDate(run.created_at)}</strong><span aria-live="polite">{phases[run.phase]}{run.finished_at && ` · ${displayDate(run.finished_at)}`}</span></div>
    <p className="search-outcomes">{finishedSearch && !hasResults ? 'This search found no matches or jobs that need your review.' :
      `${run.matches} ${run.matches === 1 ? 'match' : 'matches'} · ${run.waiting_for_review} need review`}</p>
    {finishedSearch && <p className="search-outcomes">
      <WorkspaceLink href="/">Open job inbox</WorkspaceLink>
      {run.phase === 'partial' && ' Some sources or jobs could not be checked. See Run details.'}
    </p>}
    {run.kind === 'search' && run.phase === 'error' && <p className="error">
      This search could not finish. <a href="#run-search">Run search again</a>
    </p>}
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
      </dl>
      {!!run.link_results?.length && <ul className="run-link-results" aria-label="Posting links">
        {run.link_results.map(({ url, state, error }) => <li key={url}>
          <a href={url} target="_blank" rel="noopener noreferrer">{url}</a>
          <div>{linkStates[state] ?? state}</div>
          {error && <div>{error}</div>}
        </li>)}
      </ul>}
      {failures.size > 0 && <>
        <ul aria-label="Source issues">{Array.from(failures, ([label, sources]) => <li key={label}>
          <strong>{sources.length} {sources.length === 1 ? 'source' : 'sources'} {label}</strong>
          <div>{sources.map(source => source.name).join(', ')}</div>
        </li>)}</ul>
        {technicalFailures.length > 0 && <details className="source-details">
          <summary>Technical source details</summary>
          <ul>{technicalFailures.map(({ name, error }, index) =>
            <li key={index}>{name}{error && `: ${error}`}</li>)}</ul>
        </details>}
      </>}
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
    {evidence.map((item, index) => <blockquote key={index}>{item.quote}{item.source_url && <> <a href={item.source_url} target="_blank" rel="noreferrer">Source</a></>}</blockquote>)}
  </section>;
}

const skipReasons = {
  'country-restriction': "Can't work from my country",
  'not-remote': 'Job is not remote',
  'location-error': 'Wrong job location',
  'local-employer': 'Employer is in my country',
  'below-minimum': 'Pay below my minimum',
  'work-mismatch': "Work isn't a fit",
  'missing-skills': 'Missing required skills',
  'possible-duplicate': 'Possible duplicate',
};

const restoreReasons = {
  eligible: 'I can work from my location', 'pay-acceptable': 'The compensation works for me',
  'work-relevant': 'The work is relevant to me', 'skills-sufficient': 'My experience is a good fit',
  'want-to-consider': "I'd like to consider this role", 'changed-mind': 'I changed my mind',
};

// Preserve the meaning of earlier decisions whose options were retired.
const reasonLabels: Record<string, string> = {
  location: "The location or office attendance didn't work for me", compensation: 'Compensation did not meet my needs',
  'skill-gap': 'Required experience I did not have',
  'prefer-not': 'Preferred not to apply', 'eligibility-error': 'Incorrect location or eligibility',
  'office-required': 'Office attendance required', 'hybrid-required': 'Hybrid role',
  'work-authorization': 'Missing work authorization', 'pay-undisclosed': 'Pay undisclosed',
  'pay-error': 'Incorrect pay', 'required-language': 'Missing required language',
  'job-title': 'Job title mismatch', 'desired-duties': 'Desired work missing',
  'excluded-duties': 'Includes work I want to avoid', 'years-required': 'Insufficient years of experience',
  ...skipReasons,
  ...restoreReasons,
};

export function ScreeningFeedback() {
  const { data, error, refetch } = useQuery(apiQuery<{ entries: FeedbackEntry[] }>('screening-feedback'));
  const entries = data?.entries;
  if (error) return <div className="error" role="alert">{error.message}<button type="button" className="quiet" onClick={() => void refetch()}>Retry</button></div>;
  if (!entries) return <p role="status">Loading feedback…</p>;
  if (!entries.length) return <p>No reasons added yet. Reasons you add when skipping or restoring a role will appear here.</p>;
  return <div className="feedback-summary"><p>{entries.length} recorded {entries.length === 1 ? 'reason' : 'reasons'}.</p>
    {entries.map((entry) => <section className="screening-decision" key={entry.id}>
      <strong>{entry.title} · {entry.company}</strong>
      <p>{entry.action === 'skip' ? 'Skipped' : entry.source === 'screened' ? 'Restored screened role' : 'Restored skipped role'} · {reasonLabels[entry.reason] || entry.reason}</p>
      {entry.evidence.reason && <p>Decision evidence: {entry.evidence.reason}</p>}
      {entry.evidence.evidence?.map((item, index) => <blockquote key={index}>{item.quote}{item.source_url && <> <a href={item.source_url} target="_blank" rel="noreferrer">Source</a></>}</blockquote>)}
    </section>)}
  </div>;
}

function reasonOptions(options: Record<string, string>) {
  return Object.entries(options).map(([value, label]) => <option key={value} value={value}>{label}</option>);
}

export function SelectedJob({ id, pollInterval, busy, actionError, onClose, onKeep, onApplication, onDecide }: {
  id: string; pollInterval: number | false; busy: boolean; actionError: string; onClose: () => void;
  onKeep: (job: JobDetail) => void;
  onApplication: (job: JobDetail, status: string) => void;
  onDecide: (action: 'skip' | 'restore', reason: string, id: string, version: string, status: string) => void;
}) {
  const detail = useRef<HTMLElement>(null);
  const { data: job, error, refetch } = useQuery({
    ...apiQuery<JobDetail>(`jobs/${id}`, ['job', id]),
    refetchInterval: pollInterval,
  });

  useEffect(() => {
    if (window.matchMedia('(max-width: 760px)').matches) detail.current?.focus();
  }, []);

  useEffect(() => {
    if (!actionError) return;
    detail.current?.scrollTo(0, 0);
    if (window.matchMedia('(max-width: 760px)').matches) detail.current?.scrollIntoView({ block: 'start' });
  }, [actionError]);

  const loadedId = job?.id;
  useEffect(() => {
    if (!loadedId) return;
    detail.current?.scrollTo(0, 0);
    if (!window.matchMedia('(max-width: 760px)').matches) return;
    const frame = window.requestAnimationFrame(() => detail.current?.scrollIntoView({ block: 'start' }));
    return () => window.cancelAnimationFrame(frame);
  }, [loadedId]);

  return <aside ref={detail} className="jobdetail" aria-label="Job details" tabIndex={job ? 0 : -1}>
    {actionError && <div className="error" role="alert">{actionError}</div>}
    {error && <div className="error" role="alert"><span>{error.message}</span>
      <button className="quiet" onClick={() => void refetch({ cancelRefetch: false })}>Retry</button></div>}
    <div className="detailhead">
      {job && <><span className="company">{job.company}</span><StatusBadge job={job} /></>}
      <button className="icon mobile-close" aria-label="Close details" onClick={onClose}>×</button>
    </div>
    {job ? <JobPanel job={job} busy={busy}
      onKeep={() => onKeep(job)} onApplication={status => onApplication(job, status)}
      onSkip={(...decision) => onDecide('skip', ...decision)}
      onRestore={(...decision) => onDecide('restore', ...decision)} />
      : !error && <p role="status">Loading job details…</p>}
  </aside>;
}

function JobPanel({ job, busy, onKeep, onRestore, onSkip, onApplication }: {
  job: JobDetail; busy: boolean;
  onKeep: () => void;
  onRestore: (reason: string, id: string, version: string, status: string) => void;
  onSkip: (reason: string, id: string, version: string, status: string) => void;
  onApplication: (status: string) => void;
}) {
  const [pending, setPending] = useState<{action: 'skip' | 'restore'; id: string; version: string; status: string; title: string; company: string} | null>(null);
  const [reason, setReason] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (pending && dialog.current && !dialog.current.open) dialog.current.showModal(); }, [pending]);
  useEffect(() => { setPending(null); }, [job.id, job.version]);
  const prompt = (action: 'skip' | 'restore') => { setReason(''); setPending({ action, id: job.id, version: job.version, status: job.status, title: job.title, company: job.company }); };
  const factNames = new Map(job.profile_facts.map((fact) => [fact.id, fact.text]));
  const unacted = job.status === 'Not applied yet';
  const evidence = job.evidence.filter((item) => item.fact_ids.some((id) => factNames.has(id)));
  const needsReview = unacted && job.review_pending;
  const original = job.restored_screening;
  return <>
    {pending && pending.id === job.id && pending.version === job.version && <dialog ref={dialog} aria-labelledby="decision-title" className="feedback-dialog" onCancel={(event) => { event.preventDefault(); setPending(null); }}>
      <form onSubmit={(event) => { event.preventDefault(); const decision = pending; setPending(null); void (decision.action === 'skip' ? onSkip(reason, decision.id, decision.version, decision.status) : onRestore(reason, decision.id, decision.version, decision.status)); }}>
        <h2 id="decision-title">{pending.action === 'skip' ? 'Skip this role?' : 'Restore this role?'}</h2>
        <p>{pending.title} at {pending.company}</p><label>Reason (optional)<select value={reason} onChange={(event) => setReason(event.target.value)}>
          <option value="">No reason</option>
          {reasonOptions(pending.action === 'skip' ? skipReasons : restoreReasons)}
        </select></label><div className="application-actions"><button type="button" onClick={() => setPending(null)}>Cancel</button>
        <button type="submit" disabled={busy}>{pending.action === 'skip' ? 'Skip role' : 'Restore to inbox'}</button></div>
      </form></dialog>}
    <h2>{job.title}</h2>
    <p className="jobmeta"><span>{job.location || 'Location unknown'}</span><span>{job.salary || 'Pay undisclosed'}</span><JobDate job={job} /></p>
    {job.screened_out && <ScreeningDecision title="Screened out" reason={job.reason}
      stage={job.screening_stage} evidence={job.evidence} />}
    {original?.restored_from === 'skipped' && !job.has_live_source && <p className="uncertain">Restored from your history. The current availability of this posting is unconfirmed.</p>}
    {original?.restored_from === 'skipped' && !job.has_current_assessment && <p>This posting has no saved assessment.</p>}
    {original?.outcome && <details className="posting"><summary>Original screening before restore</summary>
      <ScreeningDecision title={original.outcome === 'deferred' ? 'Deferred' : 'Screened out'} reason={original.reason}
        stage={original.screening_stage} evidence={original.evidence} /></details>}
    <div className="application-actions" aria-label="Application actions">
      {(job.screened_out || job.status === 'Decided not to apply') && <><button disabled={busy} onClick={() => void onRestore('', job.id, job.version, job.status)}>Restore to inbox</button>
        <button className="quiet" disabled={busy} onClick={() => prompt('restore')}>Restore with reason</button></>}
      {job.posting_url && <a className="button-link" href={job.posting_url} target="_blank" rel="noreferrer">View job description ↗</a>}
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
    <JobFit job={job} />
    {unacted && !needsReview && !job.screened_out && original?.version !== job.version && job.reason && <section className="outcome"><h3>{['needs_review', 'deferred'].includes(job.outcome) ? 'Screening notes' : 'Why this role matched'}</h3><p>{job.reason}</p></section>}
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
      <dl className="posting-facts"><dt>Work location</dt><dd>{job.location || 'Location unclear'}{job.location_source && <> <a href={job.location_source} target="_blank" rel="noreferrer" aria-label="Work location source">Source</a></>}</dd>
        <dt>Published compensation</dt><dd>{job.salary || 'Not disclosed'}</dd>
        {job.hq_evidence && <><dt>Employer headquarters</dt><dd>{job.hq_evidence}{job.hq_source && <> <a href={job.hq_source} target="_blank" rel="noreferrer">Source</a></>}</dd></>}
      </dl>
    </details>
    {job.description && <details className="posting"><summary>Full job description</summary><p className="description">{job.description}</p></details>}
  </>;
}
