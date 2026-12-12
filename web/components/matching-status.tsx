'use client';

import { useEffect, useState } from 'react';
import { jobMessages } from '../lib/job-messages';
import { matchingBusy } from '../lib/matching';
import type { MatchingStatus as Status } from '../lib/types';
import { useLocale, useT } from './locale-provider';
import { Popup } from './popup';
import { WorkspaceIcon } from './workspace-icon';

const MINUTE = 60_000;

/** The inbox's one line on matching, which opens what was checked, when, and what is still left. */
export function MatchingStatus({ status }: { status: Status }) {
  const t = useT(jobMessages);
  const locale = useLocale();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), MINUTE);
    return () => clearInterval(timer);
  }, []);
  const number = new Intl.NumberFormat(locale);
  const at = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' });
  const clock = new Intl.DateTimeFormat(locale, { timeStyle: 'short' });
  const { index, checking, latest_pass: pass } = status;
  const busy = matchingBusy(status);
  const first = !status.onboarding.search_completed;
  if (!pass && !busy) return null;

  const updatedAt = status.updated_at;
  const ago = (() => {
    if (!updatedAt) return '';
    const minutes = Math.round((now - Date.parse(updatedAt)) / MINUTE);
    const relative = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
    if (minutes < 60) return relative.format(-Math.max(minutes, 0), 'minute');
    if (minutes < 48 * 60) return relative.format(-Math.round(minutes / 60), 'hour');
    return relative.format(-Math.round(minutes / (24 * 60)), 'day');
  })();
  const fresh = status.new_since_visit
    ? t(status.new_since_visit === 1 ? '1 new' : '{count} new', {
        count: number.format(status.new_since_visit),
      })
    : '';
  const line = first
    ? t('Finding your first matches')
    : [busy || !updatedAt ? t('Checking new jobs') : t('Updated {time}', { time: ago }), fresh]
        .filter(Boolean)
        .join(' · ');

  const coverage =
    first && pass
      ? t('Checking the {total} open jobs that best fit your preferences: {checked} done.', {
          total: number.format(pass.total),
          checked: number.format(pass.checked),
        })
      : index?.open_jobs && index.sources
        ? t(
            'The shared job index has {jobs} open jobs. The last crawl attempted {sources} sources.',
            {
              jobs: number.format(index.open_jobs),
              sources: number.format(index.sources),
            },
          )
        : '';
  const next =
    index &&
    t('Next check after {time}.', { time: clock.format(new Date(index.next_refresh_after)) });
  const when = first
    ? t('After this, new jobs are checked twice a day.')
    : [
        updatedAt && t('Updated {time}.', { time: at.format(new Date(updatedAt)) }),
        busy &&
          checking.count > 0 &&
          t('Checking {count} more now.', { count: number.format(checking.count) }),
        next,
      ]
        .filter(Boolean)
        .join(' ');
  const delay =
    checking.delay === 'limit' && checking.resumes_at
      ? t('{count} more jobs get checked at {time}, after today’s limit resets.', {
          count: number.format(checking.count),
          time: clock.format(new Date(checking.resumes_at)),
        })
      : checking.delay === 'monthly' && checking.resumes_at
        ? t('Your monthly allowance is used up. {count} more jobs get checked on {date}.', {
            count: number.format(checking.count),
            date: new Intl.DateTimeFormat(locale, { dateStyle: 'medium' }).format(
              new Date(checking.resumes_at),
            ),
          })
        : checking.delay === 'billing'
          ? t('Checking stopped for a moment on our side. We’re on it, and no jobs are lost.')
          : '';

  return (
    <Popup className="matching-status">
      <summary data-delayed={checking.delay ? '' : undefined}>
        <span className="matching-dot" data-busy={busy || undefined} aria-hidden="true" />
        <span role="status">{line}</span>
        <WorkspaceIcon name="chevronDown" />
      </summary>
      <div className="popup-panel matching-panel">
        {coverage && <p>{coverage}</p>}
        {when && <p className="matching-when">{when}</p>}
        {delay && <p className="notice">{delay}</p>}
      </div>
    </Popup>
  );
}
