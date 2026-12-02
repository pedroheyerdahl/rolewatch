import type { JobMetadata } from './types';
import { WorkspaceLink } from './workspace-link';

export const JOB_VIEWS = [
  { id: 'review', label: 'Job inbox' },
  { id: 'applications', label: 'Applications' },
  { id: 'skipped', label: 'Skipped' },
  { id: 'screened_out', label: 'Screened out' },
] as const;

export function WorkspaceSidebar({ section, queue, setup, totals, signOutAction }: {
  section: string;
  queue: typeof JOB_VIEWS[number]['id'];
  setup: boolean;
  totals?: JobMetadata['totals'];
  signOutAction?: () => Promise<void>;
}) {
  return <aside className="app-sidebar">
    <WorkspaceLink className="brand" href="/"><span className="brand-mark" aria-hidden="true">◎</span>Rolewatch</WorkspaceLink>
    <nav className="app-nav" aria-label="Workspace">
      <div className="nav-links">
        {JOB_VIEWS.map(({ id, label }) => <WorkspaceLink key={id} href={id === 'review' ? '/' : `/?queue=${id}`}
          aria-current={section === 'jobs' && queue === id ? 'page' : undefined}>
          {label}{totals && <span className="nav-count">{totals[id]}</span>}
        </WorkspaceLink>)}
        <hr className="nav-divider" />
        <WorkspaceLink href="/?view=runs" aria-current={section === 'runs' ? 'page' : undefined}>Search runs</WorkspaceLink>
      </div>
      <WorkspaceLink href="/?view=profile" className="settings-link"
        aria-current={setup ? 'page' : undefined}>Settings</WorkspaceLink>
    </nav>
    {signOutAction && <footer className="sign-out"><form action={signOutAction}>
      <button type="submit" className="quiet">Sign out</button>
    </form></footer>}
  </aside>;
}
