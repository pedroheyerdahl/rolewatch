import Link from 'next/link';
import type { ComponentProps } from 'react';

const WORKSPACE_VIEW_PARAMS = {
  profile: 'profile',
  'search-preferences': 'criteria',
  schedule: 'schedule',
  runs: 'runs',
  stats: 'stats',
  feedback: 'feedback',
  admin: 'admin',
} as const;

type WorkspaceView = keyof typeof WORKSPACE_VIEW_PARAMS;
export const GUIDED_SETUP_PARAM = 'onboarding';

export function workspaceView(param: string | null) {
  return (Object.keys(WORKSPACE_VIEW_PARAMS) as WorkspaceView[]).find(
    (view) => WORKSPACE_VIEW_PARAMS[view] === param,
  );
}

export function workspaceHref(view: WorkspaceView, { guidedSetup = false } = {}) {
  const params = new URLSearchParams({ view: WORKSPACE_VIEW_PARAMS[view] });
  if (guidedSetup) params.set(GUIDED_SETUP_PARAM, '1');
  return `/app?${params}`;
}

export function WorkspaceLink({
  href,
  onNavigate,
  ...props
}: ComponentProps<'a'> & { href: string; onNavigate?: () => void }) {
  return (
    <Link
      {...props}
      href={href}
      prefetch={false}
      onNavigate={(event) => {
        event.preventDefault();
        onNavigate?.();
        window.history.pushState(null, '', href);
      }}
    />
  );
}
