'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useState } from 'react';
import { adminMessages } from '../lib/admin-messages';
import { api, send } from '../lib/api-client';
import { AdminHeader } from './admin-header';
import { useLocale, useT } from './locale-provider';
import { ErrorAlert, RetryAlert } from './workflow-feedback';

type IndexSummary = {
  active_sources: number;
  paused_sources: number;
  open_openings: number;
  new_on_last_crawl: number;
};
type Crawl = {
  id: number;
  scope: 'boards' | 'slow' | 'workday';
  state: 'queued' | 'running' | 'complete' | 'failed';
  slot: string;
  started_at: string | null;
  finished_at: string | null;
  subset: boolean;
  sources: number | null;
  left_unread: number | null;
  read: number;
  failed: number;
  new_openings: number;
  closed: number;
  failures: { error: string; sources: number }[];
};
type MatchRun = {
  id: string;
  workspace_id: string;
  email: string | null;
  kind: 'search' | 'live' | 'rescreen';
  state:
    'queued' | 'running' | 'screening' | 'paused' | 'complete' | 'partial' | 'error' | 'cancelled';
  error: string | null;
  created_at: string;
  finished_at: string | null;
  total: number;
  checked: number;
  matches: number;
  waiting: number;
  resumes_at: string | null;
  wait_reasons: string[];
  issues: { name: string; error: string | null; category: string; stage?: string }[];
};
const SCOPES = { boards: 'Boards', slow: 'Slow sites', workday: 'Workday' } as const;
const CRAWL_STATES = {
  queued: 'Queued',
  running: 'Running',
  complete: 'Complete',
  failed: 'Failed',
} as const;
const KINDS = { search: 'Match', live: 'Live update', rescreen: 'Preferences update' } as const;
const RUN_STATES = {
  queued: 'Queued',
  running: 'Collecting',
  screening: 'Screening',
  paused: 'Paused for billing',
  complete: 'Complete',
  partial: 'Partial',
  error: 'Failed',
  cancelled: 'Cancelled',
} as const;
const ACTIVE_RUN_STATES: MatchRun['state'][] = ['queued', 'running', 'screening', 'paused'];

/** Formatting and the expandable details row shared by the crawl and matching-pass tables. */
function usePipelineTable() {
  const t = useT(adminMessages);
  const locale = useLocale();
  const dateTime = new Intl.DateTimeFormat(locale, {
    dateStyle: 'short',
    timeStyle: 'short',
    timeZone: 'UTC',
  });
  const number = new Intl.NumberFormat(locale);
  const [open, setOpen] = useState<string>();

  function duration(start: string | null, end: string | null) {
    if (!start) return '—';
    const minutes = Math.round(((end ? Date.parse(end) : Date.now()) - Date.parse(start)) / 60_000);
    return minutes < 60
      ? t('{count} min', { count: number.format(minutes) })
      : t('{hours} h {minutes} min', {
          hours: number.format(Math.floor(minutes / 60)),
          minutes: number.format(minutes % 60),
        });
  }
  const time = (value: string | null) =>
    value ? <time dateTime={value}>{dateTime.format(new Date(value))}</time> : '—';
  const toggle = (id: string) => (
    <button
      className="pilot-admin-account"
      type="button"
      aria-expanded={open === id}
      aria-controls={open === id ? id : undefined}
      onClick={() => setOpen(open === id ? undefined : id)}
    >
      {t('Details')}
    </button>
  );
  return { t, dateTime, number, open, duration, time, toggle };
}

function useAdminList<T>(path: string) {
  return useQuery({
    queryKey: [path],
    queryFn: ({ signal }) => api<T>(path, { signal }),
    refetchInterval: 30_000,
  });
}

/** The Index crawls tab: the latest crawls and why their sources failed, refreshed while open. */
export function AdminCrawls() {
  const { t, number, open, duration, time, toggle } = usePipelineTable();
  const { data, error, isLoading, refetch } = useAdminList<{
    index: IndexSummary;
    crawls: Crawl[];
  }>('admin/crawls');
  return (
    <section className="pilot-admin" aria-label={t('Index crawls')}>
      <AdminHeader />
      {isLoading && <p role="status">{t('Loading crawls…')}</p>}
      {error && <RetryAlert error={error.message} onRetry={() => void refetch()} />}
      {data && (
        <>
          <dl className="pilot-admin-limits" aria-label={t('Job index')}>
            <div>
              <dt>{t('Active index sources')}</dt>
              <dd>{number.format(data.index.active_sources)}</dd>
            </div>
            <div>
              <dt>{t('Paused index sources')}</dt>
              <dd>{number.format(data.index.paused_sources)}</dd>
            </div>
            <div>
              <dt>{t('Open openings')}</dt>
              <dd>{number.format(data.index.open_openings)}</dd>
            </div>
            <div>
              <dt>{t('New on the last crawl')}</dt>
              <dd>{number.format(data.index.new_on_last_crawl)}</dd>
            </div>
          </dl>
          <section className="panel" aria-labelledby="admin-crawls-title">
            <h2 id="admin-crawls-title">{t('Index crawls')}</h2>
            <div className="pilot-admin-table">
              <table aria-labelledby="admin-crawls-title">
                <thead>
                  <tr>
                    <th scope="col">{t('Crawl')}</th>
                    <th scope="col">{t('State')}</th>
                    <th scope="col">{t('Started')}</th>
                    <th scope="col">{t('Duration')}</th>
                    <th scope="col">{t('Sources read')}</th>
                    <th scope="col">{t('Failed')}</th>
                    <th scope="col">{t('New / closed')}</th>
                    <th scope="col">
                      <span className="sr-only">{t('Details')}</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {data.crawls.map((crawl) => {
                    const id = `crawl-${crawl.id}`;
                    return (
                      <Fragment key={crawl.id}>
                        <tr>
                          <th scope="row">
                            {t(SCOPES[crawl.scope])}
                            {crawl.subset && <small>{t('Chosen sources')}</small>}
                          </th>
                          <td data-label={t('State')}>{t(CRAWL_STATES[crawl.state])}</td>
                          <td data-label={t('Started')}>{time(crawl.started_at)}</td>
                          <td data-label={t('Duration')}>
                            {duration(crawl.started_at, crawl.finished_at)}
                          </td>
                          <td data-label={t('Sources read')}>
                            {number.format(crawl.read)}
                            {crawl.left_unread ? (
                              <small>
                                {t('{count} left unread', {
                                  count: number.format(crawl.left_unread),
                                })}
                              </small>
                            ) : null}
                          </td>
                          <td data-label={t('Failed')}>{number.format(crawl.failed)}</td>
                          <td data-label={t('New / closed')}>
                            {number.format(crawl.new_openings)} / {number.format(crawl.closed)}
                          </td>
                          <td>{crawl.failures.length > 0 && toggle(id)}</td>
                        </tr>
                        {open === id && (
                          <tr className="pilot-admin-detail" id={id}>
                            <td colSpan={8}>
                              <ul>
                                {crawl.failures.map((failure) => (
                                  <li key={failure.error}>
                                    {t('{count} sources', {
                                      count: number.format(failure.sources),
                                    })}
                                    : {failure.error}
                                  </li>
                                ))}
                              </ul>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </section>
  );
}

/** The Matching passes tab: every account's passes, with wait reasons, issues and an admin cancel. */
export function AdminMatchPasses() {
  const { t, dateTime, number, open, duration, time, toggle } = usePipelineTable();
  const client = useQueryClient();
  const { data, error, isLoading, refetch } = useAdminList<{ match_runs: MatchRun[] }>(
    'admin/match-passes',
  );
  const cancel = useMutation({
    mutationFn: (run: MatchRun) =>
      send(`admin/workspaces/${run.workspace_id}/runs/${run.id}/cancel`, 'POST', {}),
    onSettled: () => client.invalidateQueries({ queryKey: ['admin/match-passes'] }),
  });
  return (
    <section className="pilot-admin" aria-label={t('Matching passes')}>
      <AdminHeader />
      {isLoading && <p role="status">{t('Loading matching passes…')}</p>}
      {error && <RetryAlert error={error.message} onRetry={() => void refetch()} />}
      {data && (
        <section className="panel" aria-labelledby="admin-matching-title">
          <h2 id="admin-matching-title">{t('Matching passes')}</h2>
          <p className="pilot-admin-feedback">{t('The last two days, and any still running.')}</p>
          {cancel.error && <ErrorAlert message={cancel.error.message} />}
          <div className="pilot-admin-table">
            <table aria-labelledby="admin-matching-title">
              <thead>
                <tr>
                  <th scope="col">{t('Account')}</th>
                  <th scope="col">{t('Kind')}</th>
                  <th scope="col">{t('State')}</th>
                  <th scope="col">{t('Started')}</th>
                  <th scope="col">{t('Duration')}</th>
                  <th scope="col">{t('Checked')}</th>
                  <th scope="col">{t('Matches')}</th>
                  <th scope="col">
                    <span className="sr-only">{t('Details')}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.match_runs.map((run) => {
                  const id = `match-${run.workspace_id}-${run.id}`;
                  const active = ACTIVE_RUN_STATES.includes(run.state);
                  const detailed = active || !!run.error || run.issues.length > 0;
                  return (
                    <Fragment key={id}>
                      <tr>
                        <th scope="row">{run.email ?? run.workspace_id}</th>
                        <td data-label={t('Kind')}>{t(KINDS[run.kind])}</td>
                        <td data-label={t('State')}>
                          {t(RUN_STATES[run.state])}
                          {run.waiting > 0 && run.resumes_at && (
                            <small>
                              {t('{count} wait until {time}', {
                                count: number.format(run.waiting),
                                time: dateTime.format(new Date(run.resumes_at)),
                              })}
                            </small>
                          )}
                        </td>
                        <td data-label={t('Started')}>{time(run.created_at)}</td>
                        <td data-label={t('Duration')}>
                          {duration(run.created_at, run.finished_at)}
                        </td>
                        <td data-label={t('Checked')}>
                          {t('{checked} of {total}', {
                            checked: number.format(run.checked),
                            total: number.format(run.total),
                          })}
                        </td>
                        <td data-label={t('Matches')}>{number.format(run.matches)}</td>
                        <td>{detailed && toggle(id)}</td>
                      </tr>
                      {open === id && (
                        <tr className="pilot-admin-detail" id={id}>
                          <td colSpan={8}>
                            <ul>
                              {run.error && <li>{run.error}</li>}
                              {run.wait_reasons.length > 0 && (
                                <li>
                                  {t('Waiting for: {reasons}', {
                                    reasons: run.wait_reasons.join(', '),
                                  })}
                                </li>
                              )}
                              {run.issues.map((issue) => (
                                <li key={`${issue.name}:${issue.category}:${issue.error}`}>
                                  {issue.name} · {issue.category}
                                  {issue.error && `: ${issue.error}`}
                                </li>
                              ))}
                            </ul>
                            {active && (
                              <button
                                className="quiet"
                                type="button"
                                disabled={cancel.isPending}
                                aria-busy={
                                  (cancel.isPending &&
                                    cancel.variables?.id === run.id &&
                                    cancel.variables.workspace_id === run.workspace_id) ||
                                  undefined
                                }
                                onClick={() => cancel.mutate(run)}
                              >
                                {t('Cancel pass')}
                              </button>
                            )}
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </section>
  );
}
