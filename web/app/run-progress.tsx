import { displayDate } from './api-client';
import type { Run } from './types';
import { WorkspaceLink } from './workspace-link';

const sourceFailureLabels = {
  rate_limited: 'temporarily unavailable',
  blocked: 'blocked',
  unavailable: 'no longer available',
  temporarily_unavailable: 'temporarily unavailable',
  failed: 'failed',
};

export function RunProgress({
  run,
  latest,
  earlierPending,
  onCancel,
  onScreeningPause,
  busy,
}: {
  run: Run;
  latest: boolean;
  earlierPending: number;
  onCancel?: () => void;
  onScreeningPause?: (paused: boolean) => void;
  busy: boolean;
}) {
  const reused = run.postings?.reused ?? 0;
  const hasResults = run.matches > 0 || run.waiting_for_review > 0 || reused > 0;
  const paused = run.phase === 'paused';
  const screening = run.phase === 'screening' || paused;
  const resumesAt = paused ? null : run.screening_resumes_at;
  const budgetDeferred = run.screening_budget_deferred;
  const waitingForBudget = !!resumesAt && budgetDeferred === run.pending_assessments;
  const phases = {
    queued: 'Queued',
    collecting: 'Collecting openings',
    screening: waitingForBudget ? 'Waiting to screen' : 'Screening',
    paused: 'Screening paused',
    ready: run.kind === 'live' ? 'Update complete' : hasResults ? 'Search complete' : 'No matches',
    partial: 'Completed with issues',
    error: 'Search failed',
    cancelled: 'Cancelled',
  };
  const processed = run.new_versions - run.pending_assessments;
  const timestamp = run.finished_at ?? run.created_at;
  const sourceFailures = run.source_failures.filter(
    (source) =>
      source.category !== 'rate_limited' || run.phase === 'partial' || run.phase === 'error',
  );
  const technicalFailures = sourceFailures.filter((source) => source.category !== 'rate_limited');
  const failures = new Map<string, Run['source_failures']>();
  for (const source of sourceFailures) {
    const label = sourceFailureLabels[source.category] ?? sourceFailureLabels.failed;
    const group = failures.get(label);
    if (group) group.push(source);
    else failures.set(label, [source]);
  }
  const finishedSearch =
    run.kind === 'search' && (run.phase === 'ready' || run.phase === 'partial');
  return (
    <section
      className="run-progress"
      data-latest={latest || undefined}
      aria-label="Search progress"
    >
      <div className="run-progress-head">
        <h3
          className="run-phase"
          data-phase={waitingForBudget ? 'budget-wait' : run.phase}
          aria-live="polite"
        >
          {phases[run.phase]}
        </h3>
        <time dateTime={timestamp}>
          {new Date(timestamp).toLocaleString(undefined, {
            dateStyle: 'medium',
            timeStyle: 'short',
          })}
        </time>
      </div>
      {(hasResults || screening || run.phase === 'partial') && (
        <p className="search-outcomes">
          <strong>{run.matches}</strong> newly screened {run.matches === 1 ? 'match' : 'matches'} ·{' '}
          <strong>{run.waiting_for_review}</strong> need review
          {reused > 0 && (
            <>
              {' '}
              · <strong>{reused}</strong> {reused === 1 ? 'assessment' : 'assessments'} reused
            </>
          )}
        </p>
      )}
      {run.phase === 'partial' && (
        <p className="search-outcomes">
          Some sources or jobs could not be checked. See Run details.
        </p>
      )}
      {resumesAt && (
        <p className="search-outcomes">
          Daily screening limit reached. {budgetDeferred}{' '}
          {budgetDeferred === 1 ? 'job can' : 'jobs can'} retry automatically after{' '}
          <time dateTime={resumesAt}>
            {new Date(resumesAt).toLocaleString(undefined, {
              dateStyle: 'medium',
              timeStyle: 'short',
            })}
          </time>
          .
        </p>
      )}
      {earlierPending > 0 && (
        <p className="search-outcomes">
          {earlierPending} jobs awaiting screening from earlier runs
        </p>
      )}
      {screening && run.new_versions > 0 && (
        <label className="screening-progress">
          <span>
            {processed} of {run.new_versions} processed
          </span>
          <progress max={run.new_versions} value={processed} />
        </label>
      )}
      {(onScreeningPause || onCancel) && (
        <div className="run-controls">
          {onScreeningPause && (
            <button
              type="button"
              className="quiet"
              disabled={busy}
              onClick={() => onScreeningPause(!paused)}
            >
              {paused ? 'Resume screening' : 'Pause screening'}
            </button>
          )}
          {onCancel && (
            <button type="button" className="quiet" disabled={busy} onClick={onCancel}>
              Cancel run
            </button>
          )}
        </div>
      )}
      {latest && finishedSearch && hasResults && (
        <WorkspaceLink className="button-link" href="/app">
          Open job inbox
        </WorkspaceLink>
      )}
      {latest && run.phase === 'ready' && !hasResults && (
        <WorkspaceLink className="button-link quiet" href="/app?view=criteria">
          Review search preferences
        </WorkspaceLink>
      )}
      <details className="run-details">
        <summary>Run details</summary>
        {run.current_assessment && (
          <p>
            Screening {run.current_assessment.title} at {run.current_assessment.company}
          </p>
        )}
        <dl>
          <div>
            <dt>Started</dt>
            <dd>{displayDate(run.created_at)}</dd>
          </div>
          <div>
            <dt>Source checks</dt>
            <dd>{run.source_checks}</dd>
          </div>
          {run.postings && (
            <>
              <div>
                <dt>New postings</dt>
                <dd>{run.postings.new ?? 0}</dd>
              </div>
              <div>
                <dt>Rechecks</dt>
                <dd>{run.postings.updated ?? 0}</dd>
              </div>
            </>
          )}
          {run.failed_assessments > 0 && (
            <div>
              <dt>Jobs we couldn&apos;t check</dt>
              <dd>{run.failed_assessments}</dd>
            </div>
          )}
        </dl>
        {failures.size > 0 && (
          <>
            <ul aria-label="Source issues">
              {Array.from(failures, ([label, sources]) => (
                <li key={label}>
                  <strong>
                    {sources.length} {sources.length === 1 ? 'source' : 'sources'} {label}
                  </strong>
                  <div>{sources.map((source) => source.name).join(', ')}</div>
                </li>
              ))}
            </ul>
            {technicalFailures.length > 0 && (
              <details className="source-details">
                <summary>Technical source details</summary>
                <ul>
                  {technicalFailures.map(({ name, error }, index) => (
                    <li key={index}>
                      {name}
                      {error && `: ${error}`}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </>
        )}
      </details>
    </section>
  );
}
