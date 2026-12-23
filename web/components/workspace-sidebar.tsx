import Link from 'next/link';
import { Fragment, useEffect, useRef, useState, type ComponentProps } from 'react';
import { AccountMenu, type WorkspaceAccount } from './account-menu';
import { sidebarPreferenceKey } from '../lib/browser-preferences';
import type { JobCounts } from '../lib/types';
import { useT } from './locale-provider';
import { workspaceMessages } from '../lib/workspace-messages';
import { WorkspaceIcon } from './workspace-icon';

// Keep in sync with the mobile workspace styles.
export const MOBILE_WORKSPACE = '(max-width: 760px)';

export const JOB_VIEWS = {
  review: { href: '/inbox', label: 'Job inbox', icon: 'inbox', poll: 'matching' },
  applications: {
    href: '/applications',
    label: 'Applications',
    icon: 'applications',
    poll: 'revision',
  },
  skipped: { href: '/skipped', label: 'Skipped', icon: 'skipped', poll: false },
  screened_out: {
    href: '/screened-out',
    label: 'Screened out',
    icon: 'screenedOut',
    poll: 'matching',
  },
} as const;

type NavigationItem = {
  href: string;
  label: keyof typeof workspaceMessages;
  icon: ComponentProps<typeof WorkspaceIcon>['name'];
  current: boolean;
  count?: number;
  divider?: boolean;
};

export function WorkspaceSidebar({
  pathname,
  settingsActive,
  totals,
  account,
  canAdmin,
  signOutAction,
}: {
  pathname: string;
  settingsActive: boolean;
  totals?: JobCounts;
  account?: WorkspaceAccount;
  canAdmin: boolean;
  signOutAction?: () => Promise<void>;
}) {
  const t = useT(workspaceMessages);
  const [collapsed, setCollapsed] = useState(false);
  const [mobile, setMobile] = useState(false);
  const drawer = useRef<HTMLDialogElement>(null);
  const toggleLabel = t(collapsed ? 'Expand navigation' : 'Collapse navigation');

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
    const viewport = window.matchMedia(MOBILE_WORKSPACE);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Read the viewport after hydration.
    setMobile(viewport.matches);
    function updateViewport(event: MediaQueryListEvent) {
      if (!event.matches) closeDrawer();
      setMobile(event.matches);
    }

    viewport.addEventListener('change', updateViewport);
    window.addEventListener('popstate', closeDrawer);
    return () => {
      viewport.removeEventListener('change', updateViewport);
      window.removeEventListener('popstate', closeDrawer);
    };
  }, []);

  const items: NavigationItem[] = [
    ...Object.entries(JOB_VIEWS).map(([id, view]) => ({
      ...view,
      current: pathname === view.href,
      count: totals?.[id as keyof typeof JOB_VIEWS],
    })),
    {
      href: '/stats',
      label: 'Stats & Trends',
      icon: 'stats',
      current: pathname === '/stats',
      divider: true,
    },
    {
      href: '/settings',
      label: 'Settings',
      icon: 'settings',
      current: settingsActive,
    },
  ];
  if (canAdmin) {
    items.push({
      href: '/admin',
      label: 'Admin',
      icon: 'shield',
      current: pathname === '/admin' || pathname.startsWith('/admin/'),
    });
  }
  const navigation = (onNavigate?: () => void) => (
    <nav
      className="app-nav"
      id={onNavigate ? undefined : 'workspace-navigation'}
      aria-label={t('Workspace')}
    >
      <div className="nav-links">
        {items.map(({ href, label, icon, current, count, divider }) => (
          <Fragment key={href}>
            {divider && <hr className="nav-divider" />}
            <Link
              href={href}
              prefetch={false}
              aria-current={current ? 'page' : undefined}
              onNavigate={onNavigate}
              title={collapsed && !onNavigate ? t(label) : undefined}
            >
              <span className="nav-label">
                <WorkspaceIcon name={icon} />
                <span className="nav-text">{t(label)}</span>
              </span>
              {count !== undefined && count > 0 && <span className="nav-count">{count}</span>}
            </Link>
          </Fragment>
        ))}
      </div>
    </nav>
  );

  return (
    <aside className="app-sidebar">
      <div className="sidebar-header">
        <Link className="brand" href="/inbox" prefetch={false}>
          <span className="brand-mark" aria-hidden="true" />
          <span className="sidebar-brand-name">Rolewatch</span>
        </Link>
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
        className="icon-button workspace-menu-trigger"
        aria-label={t('Menu')}
        aria-haspopup="dialog"
        aria-controls="workspace-menu"
        onClick={(event) => {
          event.currentTarget.focus();
          drawer.current?.showModal();
        }}
      >
        <WorkspaceIcon name="menu" />
      </button>
      {!mobile && <AccountMenu account={account} signOutAction={signOutAction} />}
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
            <h2 id="workspace-menu-title">{t('Menu')}</h2>
            <button
              className="icon-button"
              type="button"
              aria-label={t('Close menu')}
              onClick={() => drawer.current?.close()}
            >
              <WorkspaceIcon name="close" />
            </button>
          </header>
          {/* eslint-disable-next-line react-hooks/refs -- The ref is read only when a link invokes the navigation callback. */}
          {navigation(() => {
            drawer.current?.close();
            window.scrollTo(0, 0);
          })}
          {mobile && <AccountMenu inDrawer account={account} signOutAction={signOutAction} />}
        </div>
      </dialog>
    </aside>
  );
}
