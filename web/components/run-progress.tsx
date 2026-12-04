import { useState } from 'react';
import { pluralize } from '../lib/pluralize';
import { RUN_PHASES, waitsForScreeningBudget, type SearchRunAction } from '../lib/run-state';
import type { Run } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';
import { WorkspaceLink, workspaceHref } from './workspace-link';

const sourceFailureLabels = {
  rate_limited: 'Temporarily unavailable',
  blocked: 'Blocked',
  unavailable: 'No longer available',
  temporarily_unavailable: 'Temporarily unavailable',
  failed: 'Failed',
};

const phaseIcons = {
  queued: 'clock',
  collecting: 'search',
  screening: 'filters',
  paused: 'circlePause',
  ready: 'circleCheck',
  partial: 'circleAlert',
  error: 'screenedOut',
  cancelled: 'circleMinus',
  'budget-wait': 'clock',
} as const;

export function RunProgress({
  run,
  latest,
  earlierPending,
  onCancel,
  onScreeningPause,
  busy,
  pendingAction,
}: {
  run: Run;
  latest: boolean;
  earlierPending: number;
  onCancel?: () => void;
  onScreeningPause?: (paused: boolean) => void;
  busy: boolean;
  pendingAction?: SearchRunAction;
}) {
  const [expanded, setExpanded] = useState(() => Boolean(onCancel));
  const reused = run.postings?.reused ?? 0;
  const hasResults = run.matches > 0 || run.waiting_for_review > 0 || reused > 0;
  const paused = run.phase === 'paused';
  const screening = run.phase === 'screening' || paused;
  const resumesAt = paused ? null : run.screening_resumes_at;
  const budgetDeferred = run.screening_budget_deferred;
  const phase =
    run.phase === 'screening' && waitsForScreeningBudget(run) ? 'budget-wait' : run.phase;
  let phaseLabel = phase === 'budget-wait' ? 'Waiting to screen' : RUN_PHASES[phase];
  if (run.phase === 'ready') {
    phaseLabel =
      run.kind === 'live' ? 'Update complete' : hasResults ? RUN_PHASES.ready : 'No matches';
  }
  const processed = run.new_versions - run.pending_assessments;
  const timestamp = run.finished_at ?? run.created_at;
  const failures = new Map<string, number>();
  if (expanded) {
    for (const { category } of run.source_failures) {
      if (category === 'rate_limited' && run.phase !== 'partial' && run.phase !== 'error') continue;
      const label = sourceFailureLabels[category] ?? sourceFailureLabels.failed;
      failures.set(label, (failures.get(label) ?? 0) + 1);
    }
  }
  const finishedSearch =
    run.kind === 'search' && (run.phase === 'ready' || run.phase === 'partial');
  return (
    <section className="run-progress" aria-label="Search progress">
      <details
        className="run-entry"
        open={expanded}
        onToggle={(event) => setExpanded(event.currentTarget.open)}
      >
        <summary className="run-progress-head">
          <span className="run-status-icon" data-phase={phase}>
            <WorkspaceIcon name={phaseIcons[phase]} />
          </span>
          <span className="run-heading">
            <strong aria-live="polite">{phaseLabel}</strong>
            <span className="run-kind">
              {run.kind === 'search' ? 'Full search' : 'Background update'}
            </span>
          </span>
          <time dateTime={timestamp}>
            {new Date(timestamp).toLocaleString(undefined, {
              dateStyle: 'medium',
              timeStyle: 'short',
            })}
          </time>
          <WorkspaceIcon name="chevronDown" />
        </summary>
        {expanded && (
          <div className="run-body">
            {(hasResults || screening || run.phase === 'partial') && (
              <p className="search-outcomes">
                <strong>{run.matches}</strong> newly screened{' '}
                {pluralize(run.matches, 'match', 'matches')} ·{' '}
                <strong>{run.waiting_for_review}</strong> need review
                {reused > 0 && (
                  <>
                    {' '}
                    · <strong>{reused}</strong> {pluralize(reused, 'assessment')} reused
                  </>
                )}
              </p>
            )}
            {run.phase === 'partial' && (
              <p className="search-outcomes">Some sources or jobs could not be checked.</p>
            )}
            {resumesAt && (
              <p className="search-outcomes">
                Daily screening limit reached. {budgetDeferred} {pluralize(budgetDeferred, 'job')}{' '}
                can retry automatically after{' '}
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
                {earlierPending} {pluralize(earlierPending, 'job')} awaiting screening from earlier
                runs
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
              <div className="run-controls" data-pending-action={busy || undefined}>
                {onScreeningPause && (
                  <button
                    type="button"
                    className="quiet"
                    disabled={busy}
                    aria-busy={pendingAction === (paused ? 'resume' : 'pause') || undefined}
                    onClick={() => onScreeningPause(!paused)}
                  >
                    {paused ? 'Resume screening' : 'Pause screening'}
                  </button>
                )}
                {onCancel && (
                  <button
                    type="button"
                    className="quiet"
                    disabled={busy}
                    aria-busy={pendingAction === 'cancel' || undefined}
                    onClick={onCancel}
                  >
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
              <WorkspaceLink
                className="button-link quiet"
                href={workspaceHref('search-preferences')}
              >
                Review search preferences
              </WorkspaceLink>
            )}
            <div className="run-details">
              {run.current_assessment && (
                <p>
                  Screening {run.current_assessment.title} at {run.current_assessment.company}
                </p>
              )}
              <dl>
                <div>
                  <dt>Started</dt>
                  <dd>{new Date(run.created_at).toLocaleString()}</dd>
                </div>
                <div>
                  <dt>Collection steps</dt>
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
                  <p>Source issues</p>
                  <ul aria-label="Source issues">
                    {Array.from(failures, ([label, count]) => (
                      <li key={label}>
                        {label} ({count})
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          </div>
        )}
      </details>
    </section>
  );
}
