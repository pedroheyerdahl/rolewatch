import type { OnboardingStatus } from './types';
import { WorkspaceLink } from './workspace-link';

export function OnboardingChecklist({ status, busy, onDismiss }: {
  status: OnboardingStatus;
  busy: boolean;
  onDismiss: () => void;
}) {
  return <section className="onboarding panel" aria-labelledby="onboarding-title">
    <div className="onboarding-heading">
      <h2 id="onboarding-title">Get started</h2>
      <button type="button" className="quiet" disabled={busy} onClick={onDismiss}>Dismiss checklist</button>
    </div>
    <ol>
      <li><WorkspaceLink href="/?view=criteria">Confirm your search brief</WorkspaceLink>{status.brief_saved && <small>Done</small>}</li>
      <li><WorkspaceLink href="/?view=profile">Add profile evidence</WorkspaceLink>{status.has_evidence && <small>Done</small>}</li>
      <li><a href="#run-search" onClick={event => {
        const button = document.getElementById('run-search');
        if (button instanceof HTMLButtonElement && !button.disabled) {
          event.preventDefault();
          button.focus();
        }
      }}>Complete a search</a>{status.search_completed && <small>Done</small>}</li>
    </ol>
  </section>;
}
