'use client';

import { adminMessages } from '../lib/admin-messages';
import { useLocale, useT } from './locale-provider';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useRef, useState } from 'react';
import { api, send } from '../lib/api-client';
import type { AdminOverview } from '../lib/types';
import { AdminHeader } from './admin-header';
import { ErrorAlert, RetryAlert } from './workflow-feedback';
import { WorkspaceDialog } from './workspace-dialog';
import { WorkspaceSelect } from './workspace-select';

type Workspace = AdminOverview['workspaces'][number];

type SortKey =
  'account' | 'joined' | 'active' | 'matches' | 'opened' | 'applied' | 'skipped' | 'openai' | 'exa';

// Text starts A to Z; counts and dates start with the largest or newest.
const firstSort = (key: SortKey) => ({ key, desc: key !== 'account' });

function sortValue(row: Workspace, key: SortKey): string | number | null {
  switch (key) {
    case 'account':
      return (row.email ?? row.auth_subject).toLowerCase();
    case 'joined':
      return row.joined_at;
    case 'active':
      return row.last_activity_at;
    case 'matches':
      return row.matches;
    case 'opened':
      return row.opened_posts;
    case 'applied':
      return row.applications;
    case 'skipped':
      return row.skipped;
    case 'openai':
      return row.openai_calls;
    case 'exa':
      return row.exa_calls;
  }
}

const adminQueryKey = ['admin/workspaces'] as const;
export function PilotAdmin() {
  const t = useT(adminMessages);
  const locale = useLocale();
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeZone: 'UTC' });
  const dateTime = new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'UTC',
  });
  const number = new Intl.NumberFormat(locale);
  const dollars = new Intl.NumberFormat(locale, { style: 'currency', currency: 'USD' });

  function limit(used: number, cap: number | null) {
    return cap === null
      ? number.format(used)
      : t('{used} of {cap}', {
          used: number.format(used),
          cap: number.format(cap),
        });
  }

  const client = useQueryClient();
  const { data, error, isPending, refetch } = useQuery({
    queryKey: adminQueryKey,
    queryFn: ({ signal }) => api<AdminOverview>(adminQueryKey[0], { signal }),
    retry: false,
  });
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>();
  const [selected, setSelected] = useState<string>();
  const [pending, setPending] = useState<Workspace>();
  const [reason, setReason] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const actionButton = useRef<HTMLButtonElement | null>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const change = useMutation({
    mutationFn: ({ row, reason }: { row: Workspace; reason: string }) =>
      send(`admin/workspaces/${row.id}`, 'PATCH', {
        blocked: !row.blocked_at,
        reason,
      }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: adminQueryKey });
      dialog.current?.close();
    },
  });

  const query = search.trim().toLowerCase();
  const filtered =
    data?.workspaces.filter(
      (row) =>
        (filter === 'all' || (filter === 'blocked') === Boolean(row.blocked_at)) &&
        (row.email?.toLowerCase().includes(query) ||
          row.auth_subject.toLowerCase().includes(query)),
    ) ?? [];
  const rows = sort
    ? filtered.toSorted((a, b) => {
        const [x, y] = [sortValue(a, sort.key), sortValue(b, sort.key)];
        if (x === y) return 0;
        // Missing values sort last in either direction.
        if (x === null || y === null) return x === null ? 1 : -1;
        return (x < y ? -1 : 1) * (sort.desc ? -1 : 1);
      })
    : filtered;
  const columns: [SortKey, string][] = [
    ['account', t('Account')],
    ['joined', t('Joined')],
    ['active', t('Last active')],
    ['matches', t('Matches')],
    ['opened', t('Post opened')],
    ['applied', t('Applied')],
    ['skipped', t('Skipped')],
    ['openai', 'OpenAI'],
    ['exa', 'Exa'],
  ];

  return (
    <section className="pilot-admin" aria-label={t('Overview')}>
      <AdminHeader />
      {isPending && (
        <p className="panel" role="status">
          {t('Loading workspaces…')}
        </p>
      )}
      {error && <RetryAlert error={error.message} onRetry={() => void refetch()} />}
      {data && (
        <>
          <dl className="pilot-admin-limits">
            <div>
              <dt>{t('Workspaces')}</dt>
              <dd>{limit(data.occupied_seats, data.workspace_limit)}</dd>
            </div>
            <div>
              <dt>{t('AI spend today')}</dt>
              <dd>
                {t('{used} of {cap}', {
                  used: dollars.format(data.spend.today),
                  cap: dollars.format(data.spend.ceiling),
                })}
                <small>
                  {t('Index work {used} of {cap}', {
                    used: dollars.format(data.spend.background),
                    cap: dollars.format(data.spend.background_ceiling),
                  })}
                </small>
              </dd>
            </div>
          </dl>
          <div className="pilot-admin-filters">
            <label>
              {t('Find an account')}{' '}
              <input
                ref={searchInput}
                type="search"
                value={search}
                placeholder={t('Email or WorkOS ID')}
                onChange={(event) => setSearch(event.target.value)}
              />
            </label>
            <WorkspaceSelect
              label={t('Status')}
              value={filter}
              onChange={setFilter}
              options={[
                { value: 'all', label: t('All') },
                { value: 'active', label: t('Active') },
                { value: 'blocked', label: t('Blocked') },
              ]}
            />
            <div className="pilot-admin-sort-control">
              <WorkspaceSelect
                label={t('Sort by')}
                value={sort?.key ?? ''}
                onChange={(key) => setSort(firstSort(key as SortKey))}
                options={[
                  ...(sort ? [] : [{ value: '', label: t('Default') }]),
                  ...columns.map(([value, label]) => ({ value, label })),
                ]}
              />
              {sort && (
                <button
                  type="button"
                  aria-label={t(sort.desc ? 'Descending' : 'Ascending')}
                  onClick={() => setSort({ ...sort, desc: !sort.desc })}
                >
                  {sort.desc ? '▼' : '▲'}
                </button>
              )}
            </div>
            <p role="status">
              {t(rows.length === 1 ? '{count} workspace' : '{count} workspaces', {
                count: number.format(rows.length),
              })}
            </p>
          </div>
          {rows.length === 0 ? (
            <p className="panel">{t('No workspaces match.')}</p>
          ) : (
            <div className="pilot-admin-table">
              <table aria-label={t('Workspace activity and provider usage')} role="table">
                <thead role="rowgroup">
                  <tr role="row">
                    {columns.map(([key, label]) => (
                      <th
                        key={key}
                        scope="col"
                        role="columnheader"
                        aria-sort={
                          sort?.key !== key ? undefined : sort.desc ? 'descending' : 'ascending'
                        }
                      >
                        <button
                          className="pilot-admin-sort"
                          type="button"
                          onClick={() =>
                            setSort(sort?.key === key ? { key, desc: !sort.desc } : firstSort(key))
                          }
                        >
                          {label}
                        </button>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody role="rowgroup">
                  {rows.map((row) => (
                    <Fragment key={row.id}>
                      <tr
                        role="row"
                        className={row.blocked_at ? 'pilot-admin-blocked-row' : undefined}
                      >
                        <th scope="row" role="rowheader">
                          <button
                            className="pilot-admin-account"
                            type="button"
                            aria-expanded={selected === row.id}
                            aria-controls={selected === row.id ? `workspace-${row.id}` : undefined}
                            onClick={() => setSelected(selected === row.id ? undefined : row.id)}
                          >
                            {row.email ?? row.auth_subject}
                          </button>
                          {row.blocked_at && (
                            <span className="pilot-admin-blocked">{t('Blocked')}</span>
                          )}
                        </th>
                        <td role="cell" data-label={t('Joined')}>
                          {row.joined_at ? (
                            <time dateTime={row.joined_at}>
                              {date.format(new Date(row.joined_at))}
                            </time>
                          ) : (
                            t('Unknown')
                          )}
                        </td>
                        <td role="cell" data-label={t('Last active')}>
                          {row.last_activity_at ? (
                            <time dateTime={row.last_activity_at}>
                              {dateTime.format(new Date(row.last_activity_at))}
                            </time>
                          ) : (
                            t('Unrecorded')
                          )}
                        </td>
                        <td role="cell" data-label={t('Matches')}>
                          {number.format(row.matches)}
                        </td>
                        <td role="cell" data-label={t('Post opened')}>
                          {number.format(row.opened_posts)}
                        </td>
                        <td role="cell" data-label={t('Applied')}>
                          {number.format(row.applications)}
                        </td>
                        <td role="cell" data-label={t('Skipped')}>
                          {number.format(row.skipped)}
                        </td>
                        {(
                          [
                            ['OpenAI', row.openai_calls, row.openai_estimated_dollars],
                            ['Exa', row.exa_calls, row.exa_estimated_dollars],
                          ] as const
                        ).map(([provider, calls, estimate]) => (
                          <td key={provider} role="cell" data-label={provider}>
                            {t(calls === 1 ? '{count} call' : '{count} calls', {
                              count: number.format(calls),
                            })}
                            {typeof estimate === 'number' && (
                              <small>
                                {t('{amount} estimated', { amount: dollars.format(estimate) })}
                              </small>
                            )}
                          </td>
                        ))}
                      </tr>
                      {selected === row.id && (
                        <tr className="pilot-admin-detail" role="row" id={`workspace-${row.id}`}>
                          <td colSpan={columns.length} role="cell">
                            <dl>
                              <div>
                                <dt>{t('WorkOS ID')}</dt>
                                <dd>{row.auth_subject}</dd>
                              </div>
                              {row.last_admin_action && (
                                <div>
                                  <dt>
                                    {row.last_admin_action.blocked ? t('Blocked') : t('Unblocked')}
                                  </dt>
                                  <dd>
                                    {row.last_admin_action.reason}
                                    <small>
                                      {t('{time} by {admin}', {
                                        time: dateTime.format(
                                          new Date(row.last_admin_action.recorded_at),
                                        ),
                                        admin: row.last_admin_action.admin_subject,
                                      })}
                                    </small>
                                  </dd>
                                </div>
                              )}
                            </dl>
                            {!row.is_self && (
                              <button
                                className="quiet"
                                type="button"
                                onClick={(event) => {
                                  actionButton.current = event.currentTarget;
                                  change.reset();
                                  setReason('');
                                  setPending(row);
                                }}
                              >
                                {row.blocked_at ? t('Unblock workspace') : t('Block workspace')}
                              </button>
                            )}
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
      {pending && (
        <WorkspaceDialog
          dialogRef={dialog}
          titleId="pilot-admin-action"
          busy={change.isPending}
          onClose={() => {
            setPending(undefined);
            (actionButton.current?.isConnected
              ? actionButton.current
              : searchInput.current
            )?.focus();
          }}
        >
          <form
            onSubmit={(event) => {
              event.preventDefault();
              change.mutate({ row: pending, reason: reason.trim() });
            }}
          >
            <h2 id="pilot-admin-action">
              {pending.blocked_at ? t('Unblock workspace?') : t('Block workspace?')}
            </h2>
            <p>{pending.email ?? pending.auth_subject}</p>
            <p>
              {pending.blocked_at
                ? t('The workspace can sign in and run searches again.')
                : t(
                    'This account loses access and the worker stops starting paid requests for it.',
                  )}
            </p>
            <label>
              {t('Reason')}{' '}
              <textarea
                required
                maxLength={280}
                value={reason}
                rows={3}
                onChange={(event) => setReason(event.target.value)}
              />
            </label>
            {change.error && <ErrorAlert message={change.error.message} />}
            <div className="dialog-actions" data-pending-action={change.isPending || undefined}>
              <button
                type="button"
                className="quiet"
                disabled={change.isPending}
                onClick={() => dialog.current?.close()}
              >
                {t('Cancel')}
              </button>
              <button
                type="submit"
                disabled={change.isPending || !reason.trim()}
                aria-busy={change.isPending || undefined}
              >
                {pending.blocked_at ? t('Unblock workspace') : t('Block workspace')}
              </button>
            </div>
          </form>
        </WorkspaceDialog>
      )}
    </section>
  );
}
