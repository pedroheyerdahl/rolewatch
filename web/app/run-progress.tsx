import { displayDate } from './api-client';
import type { Run } from './types';
import { WorkspaceLink } from './workspace-link';

const sourceFailureLabels = {
  rate_limited: 'temporarily unavailable', blocked: 'blocked', unavailable: 'no longer available',
  temporarily_unavailable: 'temporarily unavailable', failed: 'failed',
};

export function RunProgress({ run, earlierPending, onCancel, busy }: {
  run: Run; earlierPending: number; onCancel?: () => void; busy: boolean;
}) {
  const phases = { queued: 'Queued', collecting: 'Collecting openings', screening: 'Screening', ready: 'Ready', partial: 'Completed with issues', error: 'Search failed', cancelled: 'Cancelled' };
  const processed = run.new_versions - run.pending_assessments;
  const startedScreening = run.phase !== 'queued' && run.phase !== 'collecting' && run.phase !== 'cancelled' && run.new_versions > 0;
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
    {onCancel && <button type="button" className="quiet" disabled={busy} onClick={onCancel}>Cancel run</button>}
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
