import { useT } from './locale-provider';
import { settingsMessages } from '../lib/settings-messages';
import { ACTIVE_RUN_PHASES } from '../lib/run-state';
import type { OnboardingStatus, Run } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';
import Link from 'next/link';

const steps = ['Experience', 'Search preferences', 'First search'] as const;

export function FirstSearch({
  status,
  phase,
  busy,
  pendingAction,
  onRun,
  onDismiss,
}: {
  status: OnboardingStatus;
  phase?: Run['phase'];
  busy: boolean;
  pendingAction?: 'first-search' | 'dismiss-setup';
  onRun: () => void;
  onDismiss: () => void;
}) {
  const t = useT(settingsMessages);
  const paused = phase === 'paused';
  const searchInProgress = phase !== undefined && (paused || ACTIVE_RUN_PHASES.includes(phase));
  const step = searchInProgress ? 2 : !status.has_evidence ? 0 : !status.brief_saved ? 1 : 2;
  const retryMessage =
    phase === 'error'
      ? t('Your first search couldn’t finish.')
      : phase === 'partial'
        ? t('Your first search finished with incomplete results.')
        : phase === 'cancelled'
          ? t('Your first search was cancelled.')
          : '';

  return (
    <section
      className="panel first-search"
      aria-labelledby="first-search-title"
      data-pending-action={busy || undefined}
    >
      <h2 id="first-search-title">{t('Find your first roles')}</h2>
      <ol className="first-search-steps" role="list" aria-label={t('First-search steps')}>
        {steps.map((label, index) => {
          const done = index === 0 ? status.has_evidence : index === 1 && status.brief_saved;
          return (
            <li key={label} aria-current={step === index ? 'step' : undefined}>
              <span className="first-search-number" aria-hidden="true">
                {done ? <WorkspaceIcon name="check" /> : index + 1}
              </span>
              {t(label)}
              {done && <span className="sr-only"> {t('complete')}</span>}
            </li>
          );
        })}
      </ol>
      <div className="first-search-next">
        {searchInProgress ? (
          <>
            <h3 aria-live="polite">
              {t(paused ? 'Your first search is paused' : 'Your first search is running')}
            </h3>
            <p>
              {paused
                ? t('You can resume screening or cancel this run.')
                : t(
                    'It takes about 15 minutes. Openings appear here as Rolewatch checks their location, pay, and fit, and we’ll email you when your first matches are ready.',
                  )}
            </p>
            <Link className={paused ? 'button-link' : 'button-link quiet'} href="/runs">
              {paused ? t('View Search runs') : t('View search progress')}
            </Link>
          </>
        ) : step === 0 ? (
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
        ) : (
          <>
            <h3>{retryMessage || t('Your search is ready')}</h3>
            <p>
              {retryMessage
                ? t('Run it again or open Search runs for details.')
                : t('Rolewatch will look for openings that match your search preferences.')}
            </p>
            {!retryMessage && (
              <p>
                {t('It will then search again weekly at this time.')}{' '}
                <Link href="/settings/schedule">{t('Change schedule')}</Link>
              </p>
            )}
            <div className="first-search-actions">
              <button
                type="button"
                disabled={busy}
                aria-busy={pendingAction === 'first-search' || undefined}
                onClick={onRun}
              >
                {retryMessage ? t('Run search again') : t('Run first search')}
              </button>
              {retryMessage && <Link href="/runs">{t('View Search runs')}</Link>}
            </div>
          </>
        )}
      </div>
      <button
        type="button"
        className="first-search-dismiss"
        disabled={busy}
        aria-busy={pendingAction === 'dismiss-setup' || undefined}
        onClick={onDismiss}
      >
        {t('Dismiss setup')}
      </button>
    </section>
  );
}
