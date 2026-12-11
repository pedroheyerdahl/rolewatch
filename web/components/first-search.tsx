import { useLocale, useT } from './locale-provider';
import { settingsMessages } from '../lib/settings-messages';
import { matchingBusy } from '../lib/matching';
import type { MatchingStatus } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';
import Link from 'next/link';

const steps = ['Experience', 'Search preferences', 'First matches'] as const;

export function FirstSearch({
  status,
  busy,
  dismissing,
  onDismiss,
}: {
  status: MatchingStatus;
  busy: boolean;
  dismissing: boolean;
  onDismiss: () => void;
}) {
  const t = useT(settingsMessages);
  const locale = useLocale();
  const number = new Intl.NumberFormat(locale);
  const { onboarding, latest_pass: pass, index } = status;
  const step = !onboarding.has_evidence ? 0 : !onboarding.brief_saved ? 1 : 2;
  // A first pass that ended early, or that waits on a limit or billing, carries on later.
  const delayed = !matchingBusy(status) && (!!pass?.finished_at || !!status.checking.delay);
  const { delay: hold, resumes_at: resumesAt } = status.checking;
  const retryAt =
    (hold === 'limit' || hold === 'monthly') && resumesAt ? resumesAt : index?.next_refresh_after;
  // A monthly allowance resets on the 1st, so that wait names the day; the others are within a day.
  const retryFormat = new Intl.DateTimeFormat(
    locale,
    hold === 'monthly' ? { dateStyle: 'medium', timeStyle: 'short' } : { timeStyle: 'short' },
  );

  return (
    <section
      className="panel first-search"
      aria-labelledby="first-search-title"
      data-pending-action={busy || undefined}
    >
      <h2 id="first-search-title">{t('Find your first roles')}</h2>
      <ol className="first-search-steps" role="list" aria-label={t('First-search steps')}>
        {steps.map((label, position) => {
          const done =
            position === 0 ? onboarding.has_evidence : position === 1 && onboarding.brief_saved;
          return (
            <li key={label} aria-current={step === position ? 'step' : undefined}>
              <span className="first-search-number" aria-hidden="true">
                {done ? <WorkspaceIcon name="check" /> : position + 1}
              </span>
              {t(label)}
              {done && <span className="sr-only"> {t('complete')}</span>}
            </li>
          );
        })}
      </ol>
      <div className="first-search-next">
        {step === 0 ? (
          <>
            <h3>{t('Start with your experience')}</h3>
            <p>
              {t(
                'Import a résumé or add a skill manually so Rolewatch can explain how the work fits your background.',
              )}
            </p>
            <Link className="button-link" href="/settings?onboarding=1">
              {t('Add your experience')}
            </Link>
          </>
        ) : step === 1 ? (
          <>
            <h3>{t('Tell us what you’re looking for')}</h3>
            <p>
              {t('Confirm the work you want and where you live, then add any other preferences.')}
            </p>
            <Link className="button-link" href="/settings/search-preferences?onboarding=1">
              {t('Confirm search preferences')}
            </Link>
          </>
        ) : delayed ? (
          <>
            <h3>{t('Your first matches are taking longer')}</h3>
            <p>
              {retryAt
                ? t('Rolewatch tries again after {time}.', {
                    time: retryFormat.format(new Date(retryAt)),
                  })
                : t('Rolewatch tries again at the next check.')}
            </p>
            {hold === 'billing' && (
              <p>
                {t('Checking stopped for a moment on our side. We’re on it, and no jobs are lost.')}
              </p>
            )}
          </>
        ) : (
          <>
            <h3 aria-live="polite">{t('Finding your first matches')}</h3>
            <p>
              {t(
                'Rolewatch is checking today’s openings against your preferences. Your best matches show up here first, and more arrive over the next few minutes. You don’t need to stay on this page.',
              )}
            </p>
            {pass && pass.total > 0 && (
              <p role="status">
                {t('{checked} of {total} checked', {
                  checked: number.format(pass.checked),
                  total: number.format(pass.total),
                })}
              </p>
            )}
            <p>{t('After that, Rolewatch checks new openings twice a day.')}</p>
          </>
        )}
      </div>
      <button
        type="button"
        className="first-search-dismiss"
        disabled={busy}
        aria-busy={dismissing || undefined}
        onClick={onDismiss}
      >
        {t('Dismiss setup')}
      </button>
    </section>
  );
}
