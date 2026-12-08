'use client';

import { adminMessages } from '../lib/admin-messages';
import { translate } from '../lib/locale';
import { useLocale, useT } from './locale-provider';

import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useRef, useState } from 'react';
import { api, apiQuery, send } from '../lib/api-client';
import { runsMessages } from '../lib/runs-messages';
import { RUN_PHASES } from '../lib/run-state';
import type { Run } from '../lib/types';
import { workspaceMessages } from '../lib/workspace-messages';
import { ApiErrorText, RetryAlert } from './workflow-feedback';
import { WorkspaceDialog } from './workspace-dialog';

type Search = Pick<Run, 'phase' | 'created_at'>;
type AdminAction = { blocked: boolean; admin_subject: string; reason: string; recorded_at: string };
type Workspace = {
  id: string;
  auth_subject: string;
  email: string | null;
  invite_source?: string | null;
  joined_at: string | null;
  last_activity_at: string | null;
  blocked_at: string | null;
  is_self: boolean;
  last_admin_action: AdminAction | null;
  latest_search: Search | null;
  searches: number;
  matches: number;
  applications: number;
  // These counts can be absent while the web service is ahead of the API.
  opened_posts?: number;
  skipped?: number;
  openai_calls: number;
  openai_estimated_dollars?: number | null;
  exa_calls: number;
  exa_estimated_dollars: number | null;
};

type Usage = { calls: number; limit: number | null };
type PendingInvitation = { email: string; approved_at: string | null };
type AdminOverview = {
  workspaces: Workspace[];
  invite_only: boolean;
  workspace_limit: number | null;
  invitations?: (PendingInvitation & { email_sent_at: string | null; source?: string | null })[];
  invite_requests?: { email: string; requested_at: string; source?: string | null }[];
  providers: { openai: Usage; exa: Usage; jev?: Usage };
  index?: {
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

type ProductFeedbackPage = {
  entries: { id: number; message: string; received_at: string }[];
  next_before: number | null;
};

function ProductFeedbackInbox({ dateTime }: { dateTime: Intl.DateTimeFormat }) {
  const t = useT(adminMessages);
  const [open, setOpen] = useState(false);
  const [cursors, setCursors] = useState<number[]>([]);
  const before = cursors.at(-1);
  const { data, error, isLoading, refetch } = useQuery({
    ...apiQuery<ProductFeedbackPage>(`admin/product-feedback${before ? `?before=${before}` : ''}`),
    enabled: open,
    retry: false,
  });
  const entries = data?.entries ?? [];
  const older = data?.next_before;

  return (
    <details
      className="panel pilot-product-feedback"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>{t('Product feedback')}</summary>
      {isLoading && <p role="status">{t('Loading feedback…')}</p>}
      {error && (
        <RetryAlert error={t('Couldn’t load product feedback.')} onRetry={() => void refetch()} />
      )}
      {data && entries.length === 0 && <p>{t('No messages yet.')}</p>}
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
        <div className="beta-feedback-actions">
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
    </details>
  );
}

type Invitation = { email: string } & (
  | { status: 'blocked'; workspace_id: string }
  | { status: 'ready'; email_sent?: boolean }
  | { status: 'waiting_for_capacity' }
  | { status: 'already_joined' | 'already_used' }
);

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
          {invite.error && (
            <p className="error" role="alert">
              <ApiErrorText message={invite.error.message} />
            </p>
          )}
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
  const [selected, setSelected] = useState<string>();
  const [pending, setPending] = useState<Workspace>();
  const [failedApprovalEmail, setFailedApprovalEmail] = useState<string>();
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
      const result = await send<Invitation>('admin/invitations/email', 'POST', invitation);
      if (result.status === 'ready' && result.email_sent === false) {
        throw new Error('Rolewatch couldn’t email {email}. Try sending the email again.');
      }
      return result;
    },
    onSuccess: async () => {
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
  const failedEmail = invitations.find(
    (row) => row.email === failedApprovalEmail && !row.email_sent_at,
  )?.email;
  const rows =
    data?.workspaces.filter(
      (row) =>
        (filter === 'all' || (filter === 'blocked') === Boolean(row.blocked_at)) &&
        (row.email?.toLowerCase().includes(query) ||
          row.auth_subject.toLowerCase().includes(query)),
    ) ?? [];

  return (
    <section className="pilot-admin" aria-labelledby="pilot-admin-title">
      <header className="app-toolbar pilot-admin-toolbar">
        <h1 id="pilot-admin-title">{workspaceText('Admin')}</h1>
        {data?.invitations && (
          <button ref={inviteButton} type="button" onClick={() => setInviteEmail('')}>
            {t('Invite user')}
          </button>
        )}
      </header>
      <ProductFeedbackInbox dateTime={dateTime} />
      {inviteEmail !== null && (
        <InviteUser
          initialEmail={inviteEmail}
          onClose={() => setInviteEmail(null)}
          emailOnApproval={!data?.at_capacity}
          onSaved={async (result) => {
            setFailedApprovalEmail(
              result.status === 'ready' && result.email_sent === false ? result.email : undefined,
            );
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
            {data.providers.jev && (
              <div>
                <dt>{t('Jev calls today')}</dt>
                <dd>{limit(data.providers.jev.calls, data.providers.jev.limit)}</dd>
              </div>
            )}
          </dl>
          {data.index && (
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
          )}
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
              {decline.error && (
                <div className="error" role="alert">
                  <ApiErrorText message={decline.error.message} />
                </div>
              )}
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
                          aria-disabled={isDeclining || !data.invitations || undefined}
                          onClick={() => {
                            if (!isDeclining && data.invitations) setInviteEmail(email);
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
            <label>
              <span id="pilot-admin-status">{t('Status')}</span>
              <select
                aria-labelledby="pilot-admin-status"
                value={filter}
                onChange={(event) => setFilter(event.target.value)}
              >
                <option value="all">{t('All')}</option>
                <option value="active">{t('Active')}</option>
                <option value="blocked">{t('Blocked')}</option>
              </select>
            </label>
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
              <table
                aria-label={t('Workspace activity and provider usage')}
                aria-describedby="pilot-admin-usage-period"
                role="table"
              >
                <caption id="pilot-admin-usage-period">
                  {t('Call counts are lifetime. OpenAI spend covers usage since tracking began.')}
                </caption>
                <thead role="rowgroup">
                  <tr role="row">
                    <th scope="col" role="columnheader">
                      {t('Account')}
                    </th>
                    <th scope="col" role="columnheader">
                      {t('Joined')}
                    </th>
                    <th scope="col" role="columnheader">
                      {t('Last active')}
                    </th>
                    <th scope="col" role="columnheader">
                      {t('Searches')}
                    </th>
                    <th scope="col" role="columnheader">
                      {t('Matches')}
                    </th>
                    <th scope="col" role="columnheader">
                      {t('Post opened')}
                    </th>
                    <th scope="col" role="columnheader">
                      {t('Applied')}
                    </th>
                    <th scope="col" role="columnheader">
                      {t('Skipped')}
                    </th>
                    <th scope="col" role="columnheader">
                      OpenAI
                    </th>
                    <th scope="col" role="columnheader">
                      Exa
                    </th>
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
                          {row.opened_posts == null
                            ? t('Unrecorded')
                            : number.format(row.opened_posts)}
                        </td>
                        <td role="cell" data-label={t('Applied')}>
                          {number.format(row.applications)}
                        </td>
                        <td role="cell" data-label={t('Skipped')}>
                          {row.skipped == null ? t('Unrecorded') : number.format(row.skipped)}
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
              {cancelInvite.error && (
                <p className="error" role="alert">
                  <ApiErrorText message={cancelInvite.error.message} />
                </p>
              )}
              {emailInvite.error && (
                <p className="error" role="alert">
                  <ApiErrorText
                    message={translate(locale, adminMessages, emailInvite.error.message, {
                      email: emailInvite.variables?.email ?? '',
                    })}
                  />
                </p>
              )}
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
              {failedEmail && (
                <p className="error" role="alert">
                  {t('Rolewatch couldn’t email {email}. Try sending the email again.', {
                    email: failedEmail,
                  })}
                </p>
              )}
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
            {change.error && (
              <p className="error" role="alert">
                <ApiErrorText message={change.error.message} />
              </p>
            )}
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
