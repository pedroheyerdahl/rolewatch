import { useState } from 'react';
import { pluralize } from '../lib/pluralize';
import { RUN_PHASES, waitsForScreeningBudget, type SearchRunAction } from '../lib/run-state';
import type { Run, ScreeningBudgetReason } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';
import Link from 'next/link';

const sourceFailureLabels = {
  rate_limited: 'Rate limited',
  blocked: 'Blocked',
  unavailable: 'No longer available',
  temporarily_unavailable: 'Temporarily unavailable',
  failed: 'Failed',
};

const billingLabels = {
  exa_billing: 'Exa billing needs attention',
  openai_billing: 'OpenAI billing needs attention',
  jev_billing: 'Jev billing needs attention',
} as const;

const budgetLabels = {
  account_screening: 'Daily screening limit reached',
  account_openai: 'Your OpenAI allowance is used up',
  shared_openai: 'Shared OpenAI limit reached',
  account_jev: 'Your Jev allowance is used up',
  shared_jev: 'Shared Jev limit reached',
  run_rechecks: 'Daily recheck limit reached for this run',
  unknown: 'Daily limit reached',
} satisfies Record<ScreeningBudgetReason, string>;

function isBudgetReason(category: string): category is ScreeningBudgetReason {
  return Object.hasOwn(budgetLabels, category);
}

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
  onCancel,
  onRetry,
  onScreeningPause,
  busy,
  pendingAction,
}: {
  run: Run;
  latest: boolean;
  onCancel?: () => void;
  onRetry?: () => void;
  onScreeningPause?: (paused: boolean) => void;
  busy: boolean;
  pendingAction?: SearchRunAction;
}) {
  const [expanded, setExpanded] = useState(() => Boolean(onCancel));
  const reused = run.postings?.reused ?? 0;
  const hasResults = run.matches > 0 || run.waiting_for_review > 0 || reused > 0;
  const rescreen = run.kind === 'rescreen';
  const paused = run.phase === 'paused';
  const screening = run.phase === 'screening' || paused;
  const resumesAt = paused ? null : run.screening_resumes_at;
  const budgetReasons = run.screening_budget_reasons ?? [];
  const budgetLabel =
    budgetReasons.length > 1
      ? 'Multiple daily limits reached'
      : budgetLabels[budgetReasons[0] ?? 'unknown'];
  const phase =
    run.phase === 'screening' && waitsForScreeningBudget(run) ? 'budget-wait' : run.phase;
  let phaseLabel = phase === 'budget-wait' ? budgetLabel : RUN_PHASES[phase];
  if (run.screening_billing_blocked) phaseLabel = 'Screening blocked';
  if (rescreen && run.phase === 'collecting') phaseLabel = 'Preparing inbox update';
  if (rescreen && run.phase === 'error') phaseLabel = 'Inbox update failed';
  if (run.phase === 'ready') {
    phaseLabel =
      run.kind !== 'search' ? 'Update complete' : hasResults ? RUN_PHASES.ready : 'No matches';
  }
  const processed = run.new_versions - run.pending_assessments;
  const timestamp = run.finished_at ?? run.created_at;
  const failures = new Map<string, number>();
  const notices = new Set<string>();
  const screeningBilling = run.error === 'jev_billing' ? 'jev_billing' : 'openai_billing';
  if (run.phase === 'cancelled' && run.error) notices.add(run.error);
  if (run.screening_billing_blocked) notices.add(billingLabels[screeningBilling]);
  let hasSourceBilling = false;
  let hasAssessmentBilling = false;
  let hasJevBilling = false;
  let hasBoardLimit = false;
  for (const { category, stage } of run.source_failures) {
    if (category === 'account_lifetime') {
      notices.add('Lifetime provider budget reached');
      continue;
    }
    if (category === 'exa_billing' || category === 'openai_billing' || category === 'jev_billing') {
      if (category === 'jev_billing') hasJevBilling = true;
      else if (stage === 'screening') hasAssessmentBilling = true;
      else hasSourceBilling = true;
      notices.add(billingLabels[category]);
      continue;
    }
    if (isBudgetReason(category)) {
      hasBoardLimit = true;
      if (budgetLabels[category] !== phaseLabel) notices.add(budgetLabels[category]);
      continue;
    }
    if (
      !expanded ||
      (category === 'rate_limited' && run.phase !== 'partial' && run.phase !== 'error')
    )
      continue;
    const label = sourceFailureLabels[category] ?? sourceFailureLabels.failed;
    failures.set(label, (failures.get(label) ?? 0) + 1);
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
              {run.kind === 'search'
                ? 'Full search'
                : rescreen
                  ? 'Inbox update'
                  : 'Background update'}
            </span>
            {notices.size > 0 && (
              <span className="run-kind" role="status">
                {[...notices].join(' · ')}
              </span>
            )}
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
              <p className="search-outcomes">
                {rescreen
                  ? 'Some jobs could not be screened.'
                  : 'Some sources or jobs could not be checked.'}
              </p>
            )}
            {(run.phase === 'partial' || run.phase === 'error') && hasSourceBilling && (
              <p className="search-outcomes">Run a new search once provider billing is restored.</p>
            )}
            {hasAssessmentBilling && (
              <p className="search-outcomes">
                Screened jobs were saved. Some pay or eligibility checks could not finish because of
                provider billing.
              </p>
            )}
            {hasJevBilling && !run.screening_billing_blocked && (
              <p className="search-outcomes">
                Screening continued through Luna while Jev was unavailable.
              </p>
            )}
            {hasBoardLimit && (
              <p className="search-outcomes">
                New titles will be checked on the next board refresh after the daily limit resets.
              </p>
            )}
            {run.screening_billing_blocked && (
              <p className="search-outcomes">
                Pending jobs are saved. Select Resume screening once{' '}
                {screeningBilling === 'jev_billing' ? 'Jev' : 'OpenAI'} billing is restored.
              </p>
            )}
            {resumesAt && (
              <p className="search-outcomes">
                {phase !== 'budget-wait' && `${budgetLabel}. `}
                {run.screening_budget_deferred} {pluralize(run.screening_budget_deferred, 'job')}{' '}
                waiting. Rolewatch will retry automatically after{' '}
                <time dateTime={resumesAt}>
                  {new Date(resumesAt).toLocaleString(undefined, {
                    dateStyle: 'medium',
                    timeStyle: 'short',
                  })}
                </time>
                .
              </p>
            )}
            {resumesAt && budgetReasons.length > 1 && (
              <ul className="search-outcomes">
                {budgetReasons.map((reason) => (
                  <li key={reason}>{budgetLabels[reason]}</li>
                ))}
              </ul>
            )}
            {resumesAt &&
              budgetReasons.includes('account_screening') &&
              run.screening_daily_call_limit && (
                <p className="search-outcomes">
                  Your account can make {run.screening_daily_call_limit.toLocaleString()} screening
                  calls a day. Some jobs use more than one call.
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
            {(onScreeningPause || onCancel || onRetry) && (
              <div className="run-controls" data-pending-action={busy || undefined}>
                {onRetry && (
                  <button
                    type="button"
                    className="quiet"
                    disabled={busy}
                    aria-busy={pendingAction === 'retry' || undefined}
                    onClick={onRetry}
                  >
                    Retry inbox update
                  </button>
                )}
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
              <Link className="button-link" href="/inbox">
                Open job inbox
              </Link>
            )}
            {latest && run.phase === 'ready' && !hasResults && !rescreen && (
              <Link className="button-link quiet" href="/settings/search-preferences">
                Review search preferences
              </Link>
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
                {!rescreen && (
                  <div>
                    <dt>Collection steps</dt>
                    <dd>{run.source_checks}</dd>
                  </div>
                )}
                {run.postings && !rescreen && (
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
