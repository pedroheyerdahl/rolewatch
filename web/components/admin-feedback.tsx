'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { adminMessages } from '../lib/admin-messages';
import { apiQuery, countRefreshOptions, send } from '../lib/api-client';
import { useLocale, useT } from './locale-provider';
import { RetryAlert } from './workflow-feedback';

type ProductFeedbackPage = {
  entries: { id: number; message: string; received_at: string }[];
  next_before: number | null;
  new_count?: number;
};

function productFeedbackQuery(before?: number) {
  return {
    ...apiQuery<ProductFeedbackPage>(`admin/product-feedback${before ? `?before=${before}` : ''}`),
    ...countRefreshOptions,
  };
}

export function AdminFeedbackLink() {
  const t = useT(adminMessages);
  const { data, isSuccess } = useQuery(productFeedbackQuery());
  const count = data?.new_count;

  return (
    <Link className="pilot-feedback-link" href="/admin/feedback">
      <span>{t('User feedback')}</span>
      {isSuccess && count !== undefined && (
        <span className="pilot-feedback-count" data-has-messages={count > 0}>
          {count ? t(count === 1 ? '1 new' : '{count} new', { count }) : 0}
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
  const queryClient = useQueryClient();
  const { mutate: markSeen } = useMutation({
    mutationFn: (id: number) =>
      send<{ new_count: number }>('admin/product-feedback/seen', 'PUT', { through_id: id }),
    onSuccess: ({ new_count }, id) => {
      const queryKey = productFeedbackQuery().queryKey;
      const latest = queryClient.getQueryData(queryKey);
      if (latest?.entries[0]?.id !== id) return;
      queryClient.setQueryData(queryKey, { ...latest, new_count });
      if (new_count > 0) void queryClient.invalidateQueries({ queryKey, exact: true });
    },
  });
  const newestUnseen =
    !before && isSuccess && (data.new_count ?? 0) > 0 ? entries[0]?.id : undefined;

  useEffect(() => {
    if (newestUnseen !== undefined) markSeen(newestUnseen);
  }, [markSeen, newestUnseen]);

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
