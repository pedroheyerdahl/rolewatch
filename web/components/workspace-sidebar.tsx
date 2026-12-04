import { Fragment, useEffect, useRef, useState, type ComponentProps } from 'react';
import { AccountMenu, type WorkspaceAccount } from './account-menu';
import { sidebarPreferenceKey } from '../lib/browser-preferences';
import type { JobCounts } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';
import { WorkspaceLink, workspaceHref } from './workspace-link';

export const JOB_VIEWS = [
  { id: 'review', label: 'Job inbox', icon: 'inbox' },
  { id: 'applications', label: 'Applications', icon: 'applications' },
  { id: 'skipped', label: 'Skipped', icon: 'skipped' },
  { id: 'screened_out', label: 'Screened out', icon: 'screenedOut' },
] as const;

type NavigationItem = {
  href: string;
  label: string;
  icon: ComponentProps<typeof WorkspaceIcon>['name'];
  current: boolean;
  count?: number;
  divider?: boolean;
};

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
  totals?: JobCounts;
  account?: WorkspaceAccount;
  canAdmin: boolean;
  signOutAction?: () => Promise<void>;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const drawer = useRef<HTMLDialogElement>(null);
  const toggleLabel = collapsed ? 'Expand navigation' : 'Collapse navigation';

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Read the browser-restored layout after hydration.
    setCollapsed(document.documentElement.hasAttribute('data-sidebar-collapsed'));
  }, []);

  function toggleNavigation() {
    const next = !collapsed;
    document.documentElement.toggleAttribute('data-sidebar-collapsed', next);
    setCollapsed(next);
    try {
      localStorage.setItem(sidebarPreferenceKey, next ? 'collapsed' : 'expanded');
    } catch {
      // The current workspace still honors the selection.
    }
  }

  useEffect(() => {
    const closeDrawer = () => drawer.current?.close();
    window.addEventListener('popstate', closeDrawer);
    return () => window.removeEventListener('popstate', closeDrawer);
  }, []);

  const items: NavigationItem[] = [
    ...JOB_VIEWS.map(({ id, label, icon }) => ({
      href: id === 'review' ? '/app' : `/app?queue=${id}`,
      label,
      icon,
      current: section === 'jobs' && queue === id,
      count: totals?.[id],
    })),
    {
      href: workspaceHref('stats'),
      label: 'Stats & Trends',
      icon: 'stats',
      current: section === 'stats',
      divider: true,
    },
    {
      href: workspaceHref('runs'),
      label: 'Search runs',
      icon: 'history',
      current: section === 'runs',
    },
    { href: workspaceHref('profile'), label: 'Settings', icon: 'settings', current: settings },
  ];
  if (canAdmin) {
    items.push({
      href: workspaceHref('admin'),
      label: 'Admin',
      icon: 'shield',
      current: section === 'admin',
    });
  }
  const navigation = (onNavigate?: () => void) => (
    <nav
      className="app-nav"
      id={onNavigate ? undefined : 'workspace-navigation'}
      aria-label="Workspace"
    >
      <div className="nav-links">
        {items.map(({ href, label, icon, current, count, divider }) => (
          <Fragment key={href}>
            {divider && <hr className="nav-divider" />}
            <WorkspaceLink
              href={href}
              aria-current={current ? 'page' : undefined}
              onNavigate={onNavigate}
              title={collapsed && !onNavigate ? label : undefined}
            >
              <span className="nav-label">
                <WorkspaceIcon name={icon} />
                <span className="nav-text">{label}</span>
              </span>
              {count !== undefined && <span className="nav-count">{count}</span>}
            </WorkspaceLink>
          </Fragment>
        ))}
      </div>
    </nav>
  );

  return (
    <aside className="app-sidebar">
      <div className="sidebar-header">
        <WorkspaceLink className="brand" href="/app">
          <span className="brand-mark" aria-hidden="true" />
          <span className="sidebar-brand-name">Rolewatch</span>
        </WorkspaceLink>
        <button
          type="button"
          className="icon-button sidebar-toggle"
          aria-label={toggleLabel}
          aria-controls="workspace-navigation"
          aria-expanded={!collapsed}
          title={toggleLabel}
          onClick={toggleNavigation}
        >
          <WorkspaceIcon name={collapsed ? 'expandSidebar' : 'collapseSidebar'} />
        </button>
      </div>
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
