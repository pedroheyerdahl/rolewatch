import { useEffect, useRef } from 'react';
import { AccountMenu, type WorkspaceAccount } from './account-menu';
import type { JobMetadata } from './types';
import { WorkspaceIcon } from './workspace-icon';
import { WorkspaceLink, workspaceHref } from './workspace-link';

export const JOB_VIEWS = [
  { id: 'review', label: 'Job inbox', icon: 'inbox' },
  { id: 'applications', label: 'Applications', icon: 'applications' },
  { id: 'skipped', label: 'Skipped', icon: 'skipped' },
  { id: 'screened_out', label: 'Screened out', icon: 'screenedOut' },
] as const;

export function WorkspaceSidebar({
  section,
  queue,
  settings,
  totals,
  account,
  canAdmin,
  signOutAction,
}: {
  section: string;
  queue: (typeof JOB_VIEWS)[number]['id'];
  settings: boolean;
  totals?: JobMetadata['totals'];
  account?: WorkspaceAccount;
  canAdmin: boolean;
  signOutAction?: () => Promise<void>;
}) {
  const drawer = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const closeDrawer = () => drawer.current?.close();
    window.addEventListener('popstate', closeDrawer);
    return () => window.removeEventListener('popstate', closeDrawer);
  }, []);

  const navigation = (onNavigate?: () => void) => (
    <nav className="app-nav" aria-label="Workspace">
      <div className="nav-links">
        {JOB_VIEWS.map(({ id, label, icon }) => (
          <WorkspaceLink
            key={id}
            href={id === 'review' ? '/app' : `/app?queue=${id}`}
            aria-current={section === 'jobs' && queue === id ? 'page' : undefined}
            onNavigate={onNavigate}
          >
            <span className="nav-label">
              <WorkspaceIcon name={icon} />
              {label}
            </span>
            {totals && <span className="nav-count">{totals[id]}</span>}
          </WorkspaceLink>
        ))}
        <hr className="nav-divider" />
        <WorkspaceLink
          href={workspaceHref('runs')}
          aria-current={section === 'runs' ? 'page' : undefined}
          onNavigate={onNavigate}
        >
          <span className="nav-label">
            <WorkspaceIcon name="history" />
            Search runs
          </span>
        </WorkspaceLink>
        <WorkspaceLink
          href={workspaceHref('profile')}
          aria-current={settings ? 'page' : undefined}
          onNavigate={onNavigate}
        >
          <span className="nav-label">
            <WorkspaceIcon name="settings" />
            Settings
          </span>
        </WorkspaceLink>
        {canAdmin && (
          <WorkspaceLink
            href={workspaceHref('admin')}
            aria-current={section === 'admin' ? 'page' : undefined}
            onNavigate={onNavigate}
          >
            <span className="nav-label">
              <WorkspaceIcon name="shield" />
              Admin
            </span>
          </WorkspaceLink>
        )}
      </div>
    </nav>
  );

  return (
    <aside className="app-sidebar">
      <WorkspaceLink className="brand" href="/app">
        <span className="brand-mark" aria-hidden="true" />
        Rolewatch
      </WorkspaceLink>
      {navigation()}
      <button
        type="button"
        className="quiet workspace-menu-trigger"
        aria-haspopup="dialog"
        aria-controls="workspace-menu"
        onClick={(event) => {
          event.currentTarget.focus();
          drawer.current?.showModal();
        }}
      >
        <WorkspaceIcon name="menu" />
        Menu
      </button>
      <AccountMenu account={account} signOutAction={signOutAction} />
      <dialog
        ref={drawer}
        id="workspace-menu"
        className="workspace-drawer"
        aria-labelledby="workspace-menu-title"
        onClick={(event) => {
          if (event.target === event.currentTarget) event.currentTarget.close();
        }}
      >
        <div className="workspace-drawer-body">
          <header className="workspace-drawer-heading">
            <h2 id="workspace-menu-title">Menu</h2>
            <button
              className="icon-button"
              type="button"
              aria-label="Close menu"
              onClick={() => drawer.current?.close()}
            >
              ×
            </button>
          </header>
          {/* eslint-disable-next-line react-hooks/refs -- The ref is read only when a link invokes the navigation callback. */}
          {navigation(() => {
            drawer.current?.close();
            window.scrollTo(0, 0);
          })}
        </div>
      </dialog>
    </aside>
  );
}
