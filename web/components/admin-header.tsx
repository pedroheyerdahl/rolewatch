'use client';

import { useQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import type { ReactNode } from 'react';
import { adminMessages } from '../lib/admin-messages';
import { apiQuery, countRefreshOptions } from '../lib/api-client';
import { workspaceMessages } from '../lib/workspace-messages';
import { useT } from './locale-provider';

export type ProductFeedbackPage = {
  entries: { id: number; message: string; received_at: string }[];
  next_before: number | null;
  new_count: number;
};

export function productFeedbackQuery(before?: number) {
  return {
    ...apiQuery<ProductFeedbackPage>(`admin/product-feedback${before ? `?before=${before}` : ''}`),
    ...countRefreshOptions,
  };
}

const ADMIN_TABS = [
  { href: '/admin', label: 'Overview' },
  { href: '/admin/crawls', label: 'Index crawls' },
  { href: '/admin/matching', label: 'Matching passes' },
  { href: '/admin/feedback', label: 'User feedback' },
] as const;

function FeedbackCount() {
  const t = useT(adminMessages);
  const { data, isSuccess } = useQuery(productFeedbackQuery());
  const count = data?.new_count;
  if (!isSuccess || count === undefined) return null;
  return (
    <>
      {' '}
      <span className="pilot-feedback-count" data-has-messages={count > 0}>
        {count ? t(count === 1 ? '1 new' : '{count} new', { count }) : 0}
      </span>
    </>
  );
}

/** The admin title, the page's own actions, and one tab per admin section. */
export function AdminHeader({ children }: { children?: ReactNode }) {
  const t = useT(adminMessages);
  const workspaceText = useT(workspaceMessages);
  const pathname = usePathname();
  return (
    <>
      <header className="app-toolbar pilot-admin-toolbar">
        <h1>{workspaceText('Admin')}</h1>
        {children}
      </header>
      <nav className="workspace-tabs" aria-label={t('Admin sections')}>
        {ADMIN_TABS.map(({ href, label }) => (
          <Link
            key={href}
            href={href}
            aria-current={pathname === href ? 'page' : undefined}
            prefetch={false}
          >
            {t(label)}
            {href === '/admin/feedback' && <FeedbackCount />}
          </Link>
        ))}
      </nav>
    </>
  );
}
