import type { OnboardingStatus } from './types';
import { WorkspaceLink } from './workspace-link';

export function OnboardingChecklist({ status, busy, searching, onRun, onDismiss }: {
  status: OnboardingStatus;
  busy: boolean;
  searching: boolean;
  onRun: () => void;
  onDismiss: () => void;
}) {
  return <section className="onboarding panel" aria-labelledby="onboarding-title">
    <div className="onboarding-heading">
      <h2 id="onboarding-title">Get started</h2>
      <button type="button" className="quiet" disabled={busy} onClick={onDismiss}>Dismiss checklist</button>
    </div>
    <p>Tell Rolewatch what you want and what you’ve done. Then run a search and review the roles it finds.</p>
    <ol>
      <li>
        <strong>Build your profile</strong>{status.has_evidence && <small>Done</small>}
        <p>Import your résumé or add skills and experience manually.</p>
        <WorkspaceLink className={!status.has_evidence ? 'button-link' : undefined}
          href="/?view=profile&onboarding=1">Open profile builder</WorkspaceLink>
      </li>
      <li>
        <strong>Set your search brief</strong>{status.brief_saved && <small>Done</small>}
        <p>Set your search targets, work locations, and pay.</p>
        <WorkspaceLink className={status.has_evidence && !status.brief_saved ? 'button-link' : undefined}
          href="/?view=criteria&onboarding=1">Review search preferences</WorkspaceLink>
      </li>
      <li>
        <strong>Find roles to review</strong>{status.search_completed && <small>Done</small>}
        <p>Rolewatch checks sources and puts roles you can review in the inbox.</p>
        {!status.search_completed && <button type="button" disabled={busy || searching || !status.brief_saved || !status.has_evidence}
          onClick={onRun}>{searching ? 'Search in progress' : 'Run first search'}</button>}
      </li>
    </ol>
  </section>;
}
