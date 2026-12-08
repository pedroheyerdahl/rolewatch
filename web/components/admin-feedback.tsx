'use client';

import { useQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { useState } from 'react';
import { adminMessages } from '../lib/admin-messages';
import { apiQuery } from '../lib/api-client';
import { useLocale, useT } from './locale-provider';
import { RetryAlert } from './workflow-feedback';

type ProductFeedbackPage = {
  entries: { id: number; message: string; received_at: string }[];
  next_before: number | null;
};

function productFeedbackQuery(before?: number) {
  return {
    ...apiQuery<ProductFeedbackPage>(`admin/product-feedback${before ? `?before=${before}` : ''}`),
    staleTime: 30_000,
    refetchOnWindowFocus: 'always' as const,
  };
}

export function AdminFeedbackLink() {
  const t = useT(adminMessages);
  const { data, isSuccess } = useQuery(productFeedbackQuery());

  return (
    <Link className="pilot-feedback-link" href="/admin/feedback">
      <span>{t('User feedback')}</span>
      {isSuccess && (
        <span className="pilot-feedback-count" data-has-messages={data.entries.length > 0}>
          {data.entries.length}
          {data.next_before && '+'}
        </span>
      )}
    </Link>
  );
}

export function AdminFeedbackInbox() {
  const t = useT(adminMessages);
  const locale = useLocale();
  const dateTime = new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'UTC',
  });
  const [cursors, setCursors] = useState<number[]>([]);
  const before = cursors.at(-1);
  const { data, error, isLoading, isSuccess, refetch } = useQuery(productFeedbackQuery(before));
  const entries = data?.entries ?? [];
  const older = data?.next_before;

  return (
    <section className="pilot-product-feedback" aria-labelledby="pilot-feedback-title">
      <header className="app-toolbar pilot-admin-toolbar">
        <h1 id="pilot-feedback-title">{t('User feedback')}</h1>
        <Link href="/admin">{t('Back to Admin')}</Link>
      </header>
      {isLoading && <p role="status">{t('Loading feedback…')}</p>}
      {error && (
        <RetryAlert error={t('Couldn’t load product feedback.')} onRetry={() => void refetch()} />
      )}
      {isSuccess && entries.length === 0 && <p>{t('No messages yet.')}</p>}
      {entries.length > 0 && (
        <ul>
          {entries.map((entry) => (
            <li key={entry.id}>
              <time dateTime={entry.received_at}>
                {dateTime.format(new Date(entry.received_at))} UTC
              </time>
              <p>{entry.message}</p>
            </li>
          ))}
        </ul>
      )}
      {(before || older) && (
        <div className="pilot-feedback-pagination">
          {before && (
            <button
              type="button"
              className="quiet"
              onClick={() => setCursors(cursors.slice(0, -1))}
            >
              {t('Newer messages')}
            </button>
          )}
          {older && (
            <button type="button" className="quiet" onClick={() => setCursors([...cursors, older])}>
              {t('Older messages')}
            </button>
          )}
        </div>
      )}
    </section>
  );
}
