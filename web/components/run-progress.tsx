import { translate } from '../lib/locale';
import { runsMessages } from '../lib/runs-messages';
import { useLocale, useT } from './locale-provider';
import { useState } from 'react';
import { RUN_PHASES, waitsForScreeningBudget, type SearchRunAction } from '../lib/run-state';
import type { Run, ScreeningBudgetReason } from '../lib/types';

type RunsMessage = keyof typeof runsMessages;
import { WorkspaceIcon } from './workspace-icon';
import Link from 'next/link';

const sourceFailureLabels = {
  rate_limited: 'Rate limited',
  blocked: 'Blocked',
  unavailable: 'No longer available',
  temporarily_unavailable: 'Temporarily unavailable',
  model_refusal: 'The model could not assess an opening',
  screening_confirmation_unavailable: 'A mandatory screening check was unavailable',
  pay_confirmation_deferred: 'Pay confirmation was deferred',
  pay_confirmation_unavailable: 'Pay confirmation was unavailable',
  eligibility_followup_deferred: 'Eligibility follow-up was deferred',
  eligibility_followup_unavailable: 'Eligibility follow-up was unavailable',
  early_exclusion_unavailable: 'The initial screening check was unavailable',
  employer_research_unavailable: 'Employer research was unavailable',
  failed: 'Failed',
} as const;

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
} as const satisfies Record<ScreeningBudgetReason, string>;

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
  const t = useT(runsMessages);
  const locale = useLocale();
  // English keeps the browser's regional date format, such as the Persian calendar.
  const dateLocale = locale === 'en' ? undefined : locale;
  const formatCount = (count: number) => (locale === 'en' ? count : count.toLocaleString(locale));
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
  // A search that found jobs leads with them; only an empty partial search warns.
  const partialWithResults = run.kind === 'search' && run.phase === 'partial' && hasResults;
  const phase =
    run.phase === 'screening' && waitsForScreeningBudget(run)
      ? 'budget-wait'
      : partialWithResults
        ? 'ready'
        : run.phase;
  let phaseLabel: RunsMessage = phase === 'budget-wait' ? budgetLabel : RUN_PHASES[phase];
  if (run.screening_billing_blocked) phaseLabel = 'Screening blocked';
  if (rescreen && run.phase === 'collecting') phaseLabel = 'Preparing inbox update';
  if (rescreen && run.phase === 'error') phaseLabel = 'Inbox update failed';
  if (run.phase === 'ready') {
    phaseLabel =
      run.kind !== 'search' ? 'Update complete' : hasResults ? RUN_PHASES.ready : 'No matches';
  }
  const processed = run.new_versions - run.pending_assessments;
  const timestamp = run.finished_at ?? run.created_at;
  const failures = new Map<RunsMessage, number>();
  const notices = new Set<RunsMessage>();
  const screeningBilling = run.error === 'jev_billing' ? 'jev_billing' : 'openai_billing';
  // A cancelled run's reason comes from the server.
  const cancelReason =
    run.phase === 'cancelled' && run.error ? translate(locale, runsMessages, run.error) : undefined;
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
    <section className="run-progress" aria-label={t('Search progress')}>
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
            <strong aria-live="polite">{t(phaseLabel)}</strong>
            <span className="run-kind">
              {run.kind === 'search'
                ? t('Full search')
                : rescreen
                  ? t('Inbox update')
                  : t('Background update')}
            </span>
            {(cancelReason || notices.size > 0) && (
              <span className="run-kind" role="status">
                {[cancelReason, ...[...notices].map((notice) => t(notice))]
                  .filter(Boolean)
                  .join(' · ')}
              </span>
            )}
          </span>
          <time dateTime={timestamp}>
            {new Date(timestamp).toLocaleString(dateLocale, {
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
                <strong>{formatCount(run.matches)}</strong>{' '}
                {t(run.matches === 1 ? 'newly screened match' : 'newly screened matches')}
                {' · '}
                <strong>{formatCount(run.waiting_for_review)}</strong> {t('need review')}
                {reused > 0 && (
                  <>
                    {' · '}
                    <strong>{formatCount(reused)}</strong>{' '}
                    {t(reused === 1 ? 'assessment reused' : 'assessments reused')}
                  </>
                )}
              </p>
            )}
            {run.phase === 'partial' && (
              <p className="search-outcomes">
                {rescreen
                  ? t('Some jobs could not be screened.')
                  : partialWithResults
                    ? t('Some job boards were busy. They will be rechecked on your next search.')
                    : t('Some sources or jobs could not be checked.')}
              </p>
            )}
            {(run.phase === 'partial' || run.phase === 'error') && hasSourceBilling && (
              <p className="search-outcomes">
                {t('Run a new search once provider billing is restored.')}
              </p>
            )}
            {hasAssessmentBilling && (
              <p className="search-outcomes">
                {t(
                  'Screened jobs were saved. Some pay or eligibility checks could not finish because of provider billing.',
                )}
              </p>
            )}
            {hasJevBilling && !run.screening_billing_blocked && (
              <p className="search-outcomes">
                {t('Screening continued through Luna while Jev was unavailable.')}
              </p>
            )}
            {hasBoardLimit && (
              <p className="search-outcomes">
                {t(
                  'New titles will be checked on the next board refresh after the daily limit resets.',
                )}
              </p>
            )}
            {run.screening_billing_blocked && (
              <p className="search-outcomes">
                {t(
                  'Pending jobs are saved. Select Resume screening once {provider} billing is restored.',
                  {
                    provider: screeningBilling === 'jev_billing' ? 'Jev' : 'OpenAI',
                  },
                )}
              </p>
            )}
            {resumesAt && (
              <p className="search-outcomes">
                {phase !== 'budget-wait' && `${t(budgetLabel)}. `}
                {t(
                  run.screening_budget_deferred === 1
                    ? '{count} job waiting. Rolewatch will retry automatically after'
                    : '{count} jobs waiting. Rolewatch will retry automatically after',
                  { count: formatCount(run.screening_budget_deferred) },
                )}{' '}
                <time dateTime={resumesAt}>
                  {new Date(resumesAt).toLocaleString(dateLocale, {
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
                  <li key={reason}>{t(budgetLabels[reason])}</li>
                ))}
              </ul>
            )}
            {resumesAt &&
              budgetReasons.includes('account_screening') &&
              run.screening_daily_call_limit && (
                <p className="search-outcomes">
                  {t(
                    'Your account can make {count} screening calls a day. Some jobs use more than one call.',
                    {
                      count: run.screening_daily_call_limit.toLocaleString(dateLocale),
                    },
                  )}
                </p>
              )}
            {screening && run.new_versions > 0 && (
              <label className="screening-progress">
                <span>
                  {t('{processed} of {total} processed', {
                    processed: formatCount(processed),
                    total: formatCount(run.new_versions),
                  })}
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
                    {t('Retry inbox update')}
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
                    {paused ? t('Resume screening') : t('Pause screening')}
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
                    {t('Cancel run')}
                  </button>
                )}
              </div>
            )}
            {latest && finishedSearch && hasResults && (
              <Link className="button-link" href="/inbox">
                {t('Open job inbox')}
              </Link>
            )}
            {latest && run.phase === 'ready' && !hasResults && !rescreen && (
              <Link className="button-link quiet" href="/settings/search-preferences">
                {t('Review search preferences')}
              </Link>
            )}
            <div className="run-details">
              {run.current_assessment && (
                <p>{t('Screening {title} at {company}', run.current_assessment)}</p>
              )}
              <dl>
                <div>
                  <dt>{t('Started')}</dt>
                  <dd>{new Date(run.created_at).toLocaleString(dateLocale)}</dd>
                </div>
                {!rescreen && (
                  <div>
                    <dt>{t('Collection steps')}</dt>
                    <dd>{run.source_checks}</dd>
                  </div>
                )}
                {run.postings && !rescreen && (
                  <>
                    <div>
                      <dt>{t('New postings')}</dt>
                      <dd>{run.postings.new ?? 0}</dd>
                    </div>
                    <div>
                      <dt>{t('Rechecks')}</dt>
                      <dd>{run.postings.updated ?? 0}</dd>
                    </div>
                  </>
                )}
              </dl>
              {failures.size > 0 && (
                <>
                  <p>{t('Source issues')}</p>
                  <ul aria-label={t('Source issues')}>
                    {Array.from(failures, ([label, count]) => (
                      <li key={label}>
                        {t(label)} ({formatCount(count)})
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
