'use client';

import { adminMessages } from '../lib/admin-messages';
import { useLocale, useT } from './locale-provider';

import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useRef, useState } from 'react';
import { api, send } from '../lib/api-client';
import { runsMessages } from '../lib/runs-messages';
import { RUN_PHASES } from '../lib/run-state';
import type { Run } from '../lib/types';
import { workspaceMessages } from '../lib/workspace-messages';
import { AdminFeedbackLink } from './admin-feedback';
import { ErrorAlert, RetryAlert } from './workflow-feedback';
import { WorkspaceDialog } from './workspace-dialog';
import { WorkspaceSelect } from './workspace-select';

type Search = Pick<Run, 'phase' | 'created_at'>;
type AdminAction = { blocked: boolean; admin_subject: string; reason: string; recorded_at: string };
type Workspace = {
  id: string;
  auth_subject: string;
  email: string | null;
  invite_source: string | null;
  joined_at: string | null;
  last_activity_at: string | null;
  blocked_at: string | null;
  is_self: boolean;
  last_admin_action: AdminAction | null;
  latest_search: Search | null;
  searches: number;
  matches: number;
  applications: number;
  opened_posts: number;
  skipped: number;
  openai_calls: number;
  openai_estimated_dollars: number | null;
  exa_calls: number;
  exa_estimated_dollars: number | null;
};

type SortKey =
  | 'account'
  | 'joined'
  | 'active'
  | 'searches'
  | 'matches'
  | 'opened'
  | 'applied'
  | 'skipped'
  | 'openai'
  | 'exa';

function sortValue(row: Workspace, key: SortKey): string | number | null {
  switch (key) {
    case 'account':
      return (row.email ?? row.auth_subject).toLowerCase();
    case 'joined':
      return row.joined_at;
    case 'active':
      return row.last_activity_at;
    case 'searches':
      return row.searches;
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

type Usage = { calls: number; limit: number | null };
type PendingInvitation = { email: string; approved_at: string | null };
type AdminOverview = {
  workspaces: Workspace[];
  invite_only: boolean;
  workspace_limit: number | null;
  invitations: (PendingInvitation & { email_sent_at: string | null; source: string | null })[];
  invite_requests: { email: string; requested_at: string; source: string | null }[];
  providers: { openai: Usage; exa: Usage };
  index: {
    active_sources: number;
    paused_sources: number;
    open_openings: number;
    new_on_last_crawl: number;
  };
};
type AdminData = AdminOverview & { at_capacity: boolean };

const adminQueryKey = ['admin/workspaces'] as const;
const declineInviteKey = ['admin/decline-invite-request'] as const;
const sendInviteKey = ['admin/send-invitation-email'] as const;
const cancelInviteKey = ['admin/cancel-invitation'] as const;

type Invitation = { email: string } & (
  | { status: 'blocked'; workspace_id: string }
  | { status: 'ready'; email_sent?: boolean }
  | { status: 'waiting_for_capacity' }
  | { status: 'already_joined' | 'already_used' }
);

function emailFailed(result: Invitation) {
  return result.status === 'ready' && result.email_sent === false;
}

function delivered(result: Invitation) {
  return result.status === 'ready' && result.email_sent === true;
}

const inviteMessages = {
  already_joined: '{name} already has access.',
  already_used: '{name} has an invitation that was already used.',
  blocked: '{name} has a blocked workspace. Unblock it to restore access.',
} as const;

function InviteUser({
  initialEmail,
  emailOnApproval,
  onClose,
  onSaved,
  onViewWorkspace,
}: {
  initialEmail: string;
  emailOnApproval: boolean;
  onClose: () => void;
  onSaved: (result: Invitation) => void;
  onViewWorkspace: (id: string, email: string) => void;
}) {
  const t = useT(adminMessages);
  const dialog = useRef<HTMLDialogElement>(null);
  const message = useRef<HTMLParagraphElement>(null);
  const [email, setEmail] = useState(initialEmail);
  const invite = useMutation({
    mutationFn: (email: string) =>
      send<Invitation>('admin/invitations/approve', 'POST', { email, send_email: emailOnApproval }),
    onSuccess: (result) => {
      if (result.status === 'ready' || result.status === 'waiting_for_capacity') {
        dialog.current?.close();
        onSaved(result);
      }
    },
  });
  const result = invite.data;
  const feedback =
    result?.status === 'ready' || result?.status === 'waiting_for_capacity' ? undefined : result;

  useEffect(() => {
    if (feedback) message.current?.focus();
  }, [feedback]);

  return (
    <WorkspaceDialog
      dialogRef={dialog}
      titleId="pilot-invite-title"
      className="pilot-invite-dialog"
      busy={invite.isPending}
      onClose={onClose}
    >
      <h2 id="pilot-invite-title">{t('Invite user')}</h2>
      {feedback ? (
        <>
          <p ref={message} tabIndex={-1}>
            {t(inviteMessages[feedback.status], { name: feedback.email })}
          </p>
          <div className="dialog-actions">
            <button type="button" className="quiet" onClick={() => dialog.current?.close()}>
              {t('Done')}
            </button>
            {feedback.status === 'blocked' && (
              <button
                type="button"
                onClick={() => {
                  dialog.current?.close();
                  onViewWorkspace(feedback.workspace_id, feedback.email);
                }}
              >
                {t('View workspace')}
              </button>
            )}
          </div>
        </>
      ) : (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            invite.mutate(email);
          }}
        >
          <p>{t('Use the email address they’ll use to sign in.')}</p>
          <label>
            {t('Email address')}{' '}
            <input
              type="email"
              required
              maxLength={254}
              autoComplete="off"
              value={email}
              readOnly={invite.isPending}
              onChange={(event) => setEmail(event.target.value)}
            />
          </label>
          {invite.error && <ErrorAlert message={invite.error.message} />}
          <div className="dialog-actions" data-pending-action={invite.isPending || undefined}>
            <button
              type="button"
              className="quiet"
              disabled={invite.isPending}
              onClick={() => dialog.current?.close()}
            >
              {t('Cancel')}
            </button>
            <button
              type="submit"
              disabled={invite.isPending}
              aria-busy={invite.isPending || undefined}
            >
              {invite.isPending
                ? t('Approving…')
                : emailOnApproval
                  ? t('Approve and email')
                  : t('Create invitation')}
            </button>
          </div>
        </form>
      )}
    </WorkspaceDialog>
  );
}

export function PilotAdmin() {
  const t = useT(adminMessages);
  const runText = useT(runsMessages);
  const workspaceText = useT(workspaceMessages);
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
    queryFn: async ({ signal }): Promise<AdminData> => {
      const overview = await api<AdminOverview>(adminQueryKey[0], { signal });
      return {
        ...overview,
        at_capacity:
          overview.workspace_limit !== null &&
          overview.workspaces.length >= overview.workspace_limit,
      };
    },
    retry: false,
  });
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>();
  const [selected, setSelected] = useState<string>();
  const [pending, setPending] = useState<Workspace>();
  const [failedEmails, setFailedEmails] = useState<string[]>([]);
  // A failure stays until a send to the same address succeeds; other invitations don't clear it.
  const trackDelivery = (result: Invitation) =>
    setFailedEmails((failed) => {
      const others = failed.filter((email) => email !== result.email);
      return emailFailed(result) ? [...others, result.email] : delivered(result) ? others : failed;
    });
  const [inviteEmail, setInviteEmail] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const actionButton = useRef<HTMLButtonElement | null>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const inviteButton = useRef<HTMLButtonElement>(null);
  const invitationsHeading = useRef<HTMLHeadingElement>(null);
  const requestsHeading = useRef<HTMLHeadingElement>(null);
  const decline = useMutation({
    mutationKey: declineInviteKey,
    mutationFn: (email: string) => send('admin/invite-requests/decline', 'POST', { email }),
    onSuccess: async (_, email) => {
      const updated = client.setQueryData<AdminData>(
        adminQueryKey,
        (current) =>
          current && {
            ...current,
            invite_requests: current.invite_requests?.filter((request) => request.email !== email),
          },
      );
      if (updated?.invite_requests?.length) {
        requestsHeading.current?.focus({ preventScroll: true });
      } else {
        (inviteButton.current ?? searchInput.current)?.focus();
      }
      await client.invalidateQueries({ queryKey: adminQueryKey });
    },
  });
  const emailInvite = useMutation({
    mutationKey: sendInviteKey,
    mutationFn: async (invitation: PendingInvitation & { resend_if_sent_at: string | null }) => {
      return send<Invitation>('admin/invitations/email', 'POST', invitation);
    },
    onSuccess: async (result) => {
      trackDelivery(result);
      await client.invalidateQueries({ queryKey: adminQueryKey });
      invitationsHeading.current?.focus({ preventScroll: true });
    },
    onError: () => client.invalidateQueries({ queryKey: adminQueryKey }),
  });
  const cancelInvite = useMutation({
    mutationKey: cancelInviteKey,
    mutationFn: (invitation: PendingInvitation) =>
      send('admin/invitations/cancel', 'POST', invitation),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: adminQueryKey });
      invitationsHeading.current?.focus({ preventScroll: true });
    },
    onError: () => client.invalidateQueries({ queryKey: adminQueryKey }),
  });
  const decliningEmails = useMutationState({
    filters: { mutationKey: declineInviteKey, status: 'pending' },
    select: (mutation) => mutation.state.variables,
  });
  const sendingEmails = useMutationState({
    filters: { mutationKey: sendInviteKey, status: 'pending' },
    select: (mutation) => (mutation.state.variables as PendingInvitation).email,
  });
  const cancelingEmails = useMutationState({
    filters: { mutationKey: cancelInviteKey, status: 'pending' },
    select: (mutation) => (mutation.state.variables as PendingInvitation).email,
  });
  const change = useMutation({
    mutationFn: ({ row, reason }: { row: Workspace; reason: string }) =>
      send<{ blocked: boolean }>(`admin/workspaces/${row.id}`, 'PATCH', {
        blocked: !row.blocked_at,
        reason,
      }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: adminQueryKey });
      dialog.current?.close();
    },
  });

  const query = search.trim().toLowerCase();
  const requests = data?.invite_requests ?? [];
  const invitations = data?.invitations ?? [];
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
    ['searches', t('Searches')],
    ['matches', t('Matches')],
    ['opened', t('Post opened')],
    ['applied', t('Applied')],
    ['skipped', t('Skipped')],
    ['openai', 'OpenAI'],
    ['exa', 'Exa'],
  ];

  return (
    <section className="pilot-admin" aria-labelledby="pilot-admin-title">
      <header className="app-toolbar pilot-admin-toolbar">
        <h1 id="pilot-admin-title">{workspaceText('Admin')}</h1>
        {data && (
          <button ref={inviteButton} type="button" onClick={() => setInviteEmail('')}>
            {t('Invite user')}
          </button>
        )}
      </header>
      <AdminFeedbackLink />
      {inviteEmail !== null && (
        <InviteUser
          initialEmail={inviteEmail}
          onClose={() => setInviteEmail(null)}
          emailOnApproval={!data?.at_capacity}
          onSaved={async (result) => {
            trackDelivery(result);
            if (cancelInvite.variables?.email === result.email) cancelInvite.reset();
            if (emailInvite.variables?.email === result.email) emailInvite.reset();
            await client.invalidateQueries({ queryKey: adminQueryKey });
            invitationsHeading.current?.focus({ preventScroll: true });
          }}
          onViewWorkspace={(id, email) => {
            setSearch(email);
            setFilter('all');
            setSelected(id);
            searchInput.current?.focus();
            void refetch();
          }}
        />
      )}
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
              <dd>
                {limit(data.workspaces.length, data.workspace_limit)}
                <small>{data.invite_only ? t('Invite-only') : t('Open signup')}</small>
              </dd>
            </div>
            <div>
              <dt>{t('OpenAI calls today')}</dt>
              <dd>{limit(data.providers.openai.calls, data.providers.openai.limit)}</dd>
            </div>
            <div>
              <dt>{t('Exa calls today')}</dt>
              <dd>{limit(data.providers.exa.calls, data.providers.exa.limit)}</dd>
            </div>
          </dl>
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
          {decline.isSuccess && (
            <p className="pilot-admin-feedback" role="status">
              {t('Request declined.')}
            </p>
          )}
          {requests.length > 0 && (
            <section className="panel" aria-labelledby="invite-requests-title">
              <h2 id="invite-requests-title" ref={requestsHeading} tabIndex={-1}>
                {t('Invite requests')}
              </h2>
              {decline.error && <ErrorAlert message={decline.error.message} />}
              <ul className="pilot-invite-list">
                {requests.map(({ email, requested_at, source }) => {
                  const isDeclining = decliningEmails.includes(email);
                  return (
                    <li key={email}>
                      <div>
                        <strong>{email}</strong>
                        <time dateTime={requested_at}>{date.format(new Date(requested_at))}</time>
                        {source && <small>{t('Source: {source}', { source: source })}</small>}
                      </div>
                      <div className="pilot-invite-actions">
                        <button
                          className="quiet"
                          type="button"
                          aria-label={t('Invite {email}', { email })}
                          aria-disabled={isDeclining || undefined}
                          onClick={() => {
                            if (!isDeclining) setInviteEmail(email);
                          }}
                        >
                          {t('Invite')}
                        </button>
                        <button
                          className="quiet"
                          type="button"
                          aria-label={t('Decline {email}', { email })}
                          disabled={isDeclining}
                          onClick={() => decline.mutate(email)}
                        >
                          {isDeclining ? t('Declining…') : t('Decline')}
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </section>
          )}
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
                onChange={(key) => setSort({ key: key as SortKey, desc: key !== 'account' })}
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
                            setSort(
                              sort?.key === key
                                ? { key, desc: !sort.desc }
                                : { key, desc: key !== 'account' },
                            )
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
                          {row.invite_source && (
                            <small>{t('Source: {source}', { source: row.invite_source })}</small>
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
                        <td role="cell" data-label={t('Searches')}>
                          {number.format(row.searches)}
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
                          <td colSpan={10} role="cell">
                            <dl>
                              <div>
                                <dt>{t('WorkOS ID')}</dt>
                                <dd>{row.auth_subject}</dd>
                              </div>
                              <div>
                                <dt>{t('Latest search')}</dt>
                                <dd>
                                  {row.latest_search ? (
                                    <>
                                      {runText(
                                        RUN_PHASES[row.latest_search.phase] ??
                                          row.latest_search.phase,
                                      )}{' '}
                                      ·{' '}
                                      <time dateTime={row.latest_search.created_at}>
                                        {dateTime.format(new Date(row.latest_search.created_at))}
                                      </time>
                                    </>
                                  ) : (
                                    t('Not started')
                                  )}
                                </dd>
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
          {(invitations.length > 0 || cancelInvite.isSuccess) && (
            <section className="panel" aria-labelledby="pending-invitations-title">
              <h2 id="pending-invitations-title" ref={invitationsHeading} tabIndex={-1}>
                {t('Pending invitations')}
              </h2>
              {cancelInvite.isSuccess && (
                <p role="status">
                  {t('Invitation canceled for {email}.', { email: cancelInvite.variables.email })}
                </p>
              )}
              {cancelInvite.error && <ErrorAlert message={cancelInvite.error.message} />}
              {emailInvite.error && <ErrorAlert message={emailInvite.error.message} />}
              {emailInvite.data?.status === 'ready' &&
                emailInvite.data.email_sent &&
                invitations.some((row) => row.email === emailInvite.data?.email) && (
                  <p role="status">
                    {t(
                      emailInvite.variables?.resend_if_sent_at
                        ? 'Invitation resent to {email}.'
                        : 'Invitation emailed to {email}.',
                      { email: emailInvite.data.email },
                    )}
                  </p>
                )}
              {failedEmails
                .filter((email) => invitations.some((row) => row.email === email))
                .map((email) => (
                  <p key={email} className="error" role="alert">
                    {t('Rolewatch couldn’t email {email}. Try sending the email again.', { email })}
                  </p>
                ))}
              <ul className="pilot-invite-list">
                {invitations.map(({ email, approved_at, email_sent_at, source }) => {
                  const isSending = sendingEmails.includes(email);
                  const isCanceling = cancelingEmails.includes(email);
                  const busy = isSending || isCanceling;

                  return (
                    <li key={email}>
                      <div>
                        <span>{email}</span>
                        <small>{email_sent_at ? t('Email sent') : t('Email not sent')}</small>
                        {source && <small>{t('Source: {source}', { source: source })}</small>}
                      </div>
                      <div className="pilot-invite-actions" data-pending-action={busy || undefined}>
                        {!data.at_capacity && (
                          <button
                            type="button"
                            className="quiet"
                            aria-label={t(
                              email_sent_at ? 'Resend email to {email}' : 'Send email to {email}',
                              { email },
                            )}
                            disabled={busy}
                            aria-busy={isSending || undefined}
                            onClick={() =>
                              emailInvite.mutate({
                                email,
                                approved_at,
                                resend_if_sent_at: email_sent_at,
                              })
                            }
                          >
                            {isSending
                              ? t('Sending…')
                              : t(email_sent_at ? 'Resend email' : 'Send email')}
                          </button>
                        )}
                        <button
                          type="button"
                          className="quiet"
                          aria-label={t('Cancel invite for {email}', { email })}
                          disabled={busy}
                          aria-busy={isCanceling || undefined}
                          onClick={() => {
                            if (
                              window.confirm(
                                t('Cancel the pending invitation for {email}?', { email }),
                              )
                            ) {
                              cancelInvite.mutate({ email, approved_at });
                            }
                          }}
                        >
                          {isCanceling ? t('Canceling…') : t('Cancel invite')}
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
              {data.at_capacity && (
                <p>{t('You can send more invitations when a workspace slot opens.')}</p>
              )}
            </section>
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
