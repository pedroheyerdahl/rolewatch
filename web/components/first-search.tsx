import { ACTIVE_RUN_PHASES } from '../lib/run-state';
import type { OnboardingStatus, Run } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';
import { WorkspaceLink, workspaceHref } from './workspace-link';

const steps = ['Experience', 'Search preferences', 'First search'];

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
  const paused = phase === 'paused';
  const searchInProgress = phase !== undefined && (paused || ACTIVE_RUN_PHASES.includes(phase));
  const step = searchInProgress ? 2 : !status.has_evidence ? 0 : !status.brief_saved ? 1 : 2;
  const retryMessage =
    phase === 'error'
      ? 'Your first search couldn’t finish.'
      : phase === 'partial'
        ? 'Your first search finished with incomplete results.'
        : phase === 'cancelled'
          ? 'Your first search was cancelled.'
          : '';

  return (
    <section
      className="panel first-search"
      aria-labelledby="first-search-title"
      data-pending-action={busy || undefined}
    >
      <h2 id="first-search-title">Find your first roles</h2>
      <ol className="first-search-steps" role="list" aria-label="First-search steps">
        {steps.map((label, index) => {
          const done = index === 0 ? status.has_evidence : index === 1 && status.brief_saved;
          return (
            <li key={label} aria-current={step === index ? 'step' : undefined}>
              <span className="first-search-number" aria-hidden="true">
                {done ? <WorkspaceIcon name="check" /> : index + 1}
              </span>
              {label}
              {done && <span className="sr-only"> complete</span>}
            </li>
          );
        })}
      </ol>
      <div className="first-search-next">
        {searchInProgress ? (
          <>
            <h3 aria-live="polite">Your first search is {paused ? 'paused' : 'running'}</h3>
            <p>
              {paused
                ? 'You can resume screening or cancel this run.'
                : 'Openings will appear here as Rolewatch checks their location, pay, and fit.'}
            </p>
            <WorkspaceLink
              className={paused ? 'button-link' : 'button-link quiet'}
              href={workspaceHref('runs')}
            >
              {paused ? 'View Search runs' : 'View search progress'}
            </WorkspaceLink>
          </>
        ) : step === 0 ? (
          <>
            <h3>Start with your experience</h3>
            <p>
              Import a résumé or add a skill manually so Rolewatch can explain how the work fits
              your background.
            </p>
            <WorkspaceLink
              className="button-link"
              href={workspaceHref('profile', { guidedSetup: true })}
            >
              Add your experience
            </WorkspaceLink>
          </>
        ) : step === 1 ? (
          <>
            <h3>Tell us what you’re looking for</h3>
            <p>Confirm the work you want and where you live, then add any other preferences.</p>
            <WorkspaceLink
              className="button-link"
              href={workspaceHref('search-preferences', { guidedSetup: true })}
            >
              Confirm search preferences
            </WorkspaceLink>
          </>
        ) : (
          <>
            <h3>{retryMessage || 'Your search is ready'}</h3>
            <p>
              {retryMessage
                ? 'Run it again or open Search runs for details.'
                : 'Rolewatch will look for openings that match your search preferences.'}
            </p>
            <div className="first-search-actions">
              <button
                type="button"
                disabled={busy}
                aria-busy={pendingAction === 'first-search' || undefined}
                onClick={onRun}
              >
                {retryMessage ? 'Run search again' : 'Run first search'}
              </button>
              {retryMessage && (
                <WorkspaceLink href={workspaceHref('runs')}>View Search runs</WorkspaceLink>
              )}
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
        Dismiss setup
      </button>
    </section>
  );
}
