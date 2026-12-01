import type { JobBrowse } from './types';
import { WorkspaceLink } from './workspace-link';

export const JOB_VIEWS = [
  { id: 'review', label: 'Job inbox' },
  { id: 'applications', label: 'Applications' },
  { id: 'screened_out', label: 'Screened out' },
  { id: 'skipped', label: 'Skipped' },
] as const;

const INSIGHTS = [
  { id: 'runs', label: 'Search runs' },
  { id: 'feedback', label: 'Screening feedback' },
  { id: 'baseline', label: 'Ranking history' },
] as const;

export function WorkspaceSidebar({ section, queue, setup, totals, onNavigate, signOutAction }: {
  section: string;
  queue: typeof JOB_VIEWS[number]['id'];
  setup: boolean;
  totals?: JobBrowse['totals'];
  onNavigate: () => void;
  signOutAction?: () => Promise<void>;
}) {
  return <aside className="app-sidebar">
    <WorkspaceLink className="brand" href="/"><span className="brand-mark" aria-hidden="true">◎</span>Rolewatch</WorkspaceLink>
    <nav className="app-nav" aria-label="Workspace">
      <div className="nav-group" role="group" aria-labelledby="nav-work">
        <span className="nav-label" id="nav-work">Work</span>
        <div className="nav-links">
          {JOB_VIEWS.map(({ id, label }) => <WorkspaceLink key={id} href={id === 'review' ? '/' : `/?queue=${id}`}
            onNavigate={onNavigate} aria-current={section === 'jobs' && queue === id ? 'page' : undefined}>
            {label}{totals && <span className="nav-count">{totals[id]}</span>}
          </WorkspaceLink>)}
        </div>
      </div>
      <div className="nav-group" role="group" aria-label="Setup">
        <WorkspaceLink href="/?view=criteria" onNavigate={onNavigate} aria-current={setup ? 'page' : undefined}>Setup</WorkspaceLink>
      </div>
      <div className="nav-group" role="group" aria-labelledby="nav-insights">
        <span className="nav-label" id="nav-insights">Insights</span>
        <div className="nav-links">
          {INSIGHTS.map(({ id, label }) => <WorkspaceLink key={id} href={`/?view=${id}`} onNavigate={onNavigate}
            aria-current={section === id ? 'page' : undefined}>{label}</WorkspaceLink>)}
        </div>
      </div>
    </nav>
    {signOutAction && <footer className="sign-out"><form action={signOutAction}>
      <button type="submit" className="quiet">Sign out</button>
    </form></footer>}
  </aside>;
}
