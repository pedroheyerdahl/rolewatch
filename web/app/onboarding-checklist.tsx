import type { OnboardingStatus } from './types';
import { WorkspaceLink } from './workspace-link';

export function OnboardingChecklist({ status, busy, searching, onRun, onDismiss }: {
  status: OnboardingStatus;
  busy: boolean;
  searching: boolean;
  onRun: () => void;
  onDismiss: () => void;
}) {
  const nextStep = !status.has_evidence ? 'profile' : !status.brief_saved ? 'preferences' : 'search';
  return <section className="onboarding panel" aria-labelledby="onboarding-title">
    <div className="onboarding-heading">
      <h2 id="onboarding-title">Get started</h2>
      <button type="button" className="quiet" disabled={busy} onClick={onDismiss}>Dismiss checklist</button>
    </div>
    <ol>
      <li aria-current={nextStep === 'profile' ? 'step' : undefined}>
        <strong>Build your profile</strong>{status.has_evidence && <span className="tag onboarding-done">Done</span>}
        {!status.has_evidence && <p>Import your résumé or add skills and experience manually.</p>}
        <WorkspaceLink className={nextStep === 'profile' ? 'button-link' : undefined}
          href="/?view=profile&onboarding=1">Open profile builder</WorkspaceLink>
      </li>
      <li aria-current={nextStep === 'preferences' ? 'step' : undefined}>
        <strong>Set your search preferences</strong>{status.brief_saved && <span className="tag onboarding-done">Done</span>}
        {!status.brief_saved && <p>Add the work you want, your country of residence, and your minimum pay.</p>}
        <WorkspaceLink className={nextStep === 'preferences' ? 'button-link' : undefined}
          href="/?view=criteria&onboarding=1">Review search preferences</WorkspaceLink>
      </li>
      <li aria-current={nextStep === 'search' && !status.search_completed ? 'step' : undefined}>
        <strong>Find roles to review</strong>{status.search_completed && <span className="tag onboarding-done">Done</span>}
        {!status.search_completed && nextStep !== 'search' &&
          <p>Complete the first two steps to start your search.</p>}
        {!status.search_completed && <button type="button" disabled={busy || searching || nextStep !== 'search'}
          onClick={onRun}>{searching ? 'Search in progress' : 'Run first search'}</button>}
        {searching && <WorkspaceLink href="/?view=runs">View search progress</WorkspaceLink>}
      </li>
    </ol>
  </section>;
}
