import { AccountMenu, type WorkspaceAccount } from './account-menu';
import type { JobMetadata } from './types';
import { WorkspaceIcon } from './workspace-icon';
import { WorkspaceLink } from './workspace-link';

export const JOB_VIEWS = [
  { id: 'review', label: 'Job inbox', icon: 'inbox' },
  { id: 'applications', label: 'Applications', icon: 'applications' },
  { id: 'skipped', label: 'Skipped', icon: 'skipped' },
  { id: 'screened_out', label: 'Screened out', icon: 'screenedOut' },
] as const;

export function WorkspaceSidebar({ section, queue, setup, totals, account, signOutAction }: {
  section: string;
  queue: typeof JOB_VIEWS[number]['id'];
  setup: boolean;
  totals?: JobMetadata['totals'];
  account?: WorkspaceAccount;
  signOutAction?: () => Promise<void>;
}) {
  return <aside className="app-sidebar">
    <WorkspaceLink className="brand" href="/"><span className="brand-mark" aria-hidden="true">◎</span>Rolewatch</WorkspaceLink>
    <nav className="app-nav" aria-label="Workspace">
      <div className="nav-links">
        {JOB_VIEWS.map(({ id, label, icon }) => <WorkspaceLink key={id} href={id === 'review' ? '/' : `/?queue=${id}`}
          aria-current={section === 'jobs' && queue === id ? 'page' : undefined}>
          <span className="nav-label"><WorkspaceIcon name={icon} />{label}</span>
          {totals && <span className="nav-count">{totals[id]}</span>}
        </WorkspaceLink>)}
        <hr className="nav-divider" />
        <WorkspaceLink href="/?view=runs" aria-current={section === 'runs' ? 'page' : undefined}>
          <span className="nav-label"><WorkspaceIcon name="history" />Search runs</span>
        </WorkspaceLink>
        <WorkspaceLink href="/?view=profile" aria-current={setup ? 'page' : undefined}>
          <span className="nav-label"><WorkspaceIcon name="settings" />Settings</span>
        </WorkspaceLink>
      </div>
    </nav>
    <AccountMenu account={account} signOutAction={signOutAction} />
  </aside>;
}
