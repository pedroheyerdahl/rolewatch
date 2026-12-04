'use client';

import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useRef, useState } from 'react';
import { api, send } from './api-client';

type Search = { phase: string; created_at: string; matches: number };
type AdminAction = { blocked: boolean; admin_subject: string; reason: string; recorded_at: string };
type Workspace = {
  id: string;
  auth_subject: string;
  email: string | null;
  joined_at: string | null;
  last_activity_at: string | null;
  blocked_at: string | null;
  is_self: boolean;
  last_admin_action: AdminAction | null;
  first_search: Search | null;
  latest_search: Search | null;
  applications: number;
  openai_calls: number;
  input_tokens: number;
  output_tokens: number;
  exa_calls: number;
  exa_estimated_dollars: number | null;
};

type Usage = { calls: number; limit: number | null };
type AdminOverview = {
  workspaces: Workspace[];
  workspace_limit: number | null;
  pending_invitations?: string[];
  emailed_invitations?: string[];
  invite_requests?: { email: string; requested_at: string }[];
  providers: { openai: Usage; exa: Usage };
};
type AdminData = AdminOverview & { pending_invitations: string[]; at_capacity: boolean };

const adminQueryKey = ['admin/workspaces'] as const;
const declineInviteKey = ['admin/decline-invite-request'] as const;
const sendInviteKey = ['admin/send-invitation-email'] as const;
const date = new Intl.DateTimeFormat('en', { dateStyle: 'medium', timeZone: 'UTC' });
const dateTime = new Intl.DateTimeFormat('en', {
  dateStyle: 'medium',
  timeStyle: 'short',
  timeZone: 'UTC',
});
const number = new Intl.NumberFormat('en');
const dollars = new Intl.NumberFormat('en', {
  style: 'currency',
  currency: 'USD',
  maximumFractionDigits: 4,
});
const phases: Record<string, string> = {
  queued: 'Queued',
  collecting: 'Collecting',
  screening: 'Screening',
  ready: 'Complete',
  partial: 'Partial',
  error: 'Failed',
  cancelled: 'Cancelled',
};

function count(value: number, unit: string) {
  return `${number.format(value)} ${unit}${value === 1 ? '' : 's'}`;
}

function limit(used: number, cap: number | null) {
  return cap === null ? number.format(used) : `${number.format(used)} of ${number.format(cap)}`;
}

type Invitation = { email: string } & (
  | { status: 'blocked'; workspace_id: string }
  | { status: 'ready'; email_sent?: boolean }
  | { status: 'waiting_for_capacity' }
  | { status: 'already_joined' | 'already_used' }
);

const inviteMessages = {
  already_joined: ' already has access. They can use this link to sign in.',
  already_used: ' has an invitation that was already used.',
  blocked: ' has a blocked workspace. Unblock it to restore access.',
};

function CopyInviteLink() {
  const [status, setStatus] = useState<'idle' | 'copied' | 'manual'>('idle');
  async function copyLink() {
    try {
      await navigator.clipboard.writeText(new URL('/sign-in', window.location.origin).href);
      setStatus('copied');
    } catch {
      setStatus('manual');
    }
  }
  return (
    <>
      <button type="button" className="quiet" onClick={copyLink}>
        Copy invite link
      </button>
      <span role="status">
        {status === 'copied'
          ? 'Link copied.'
          : status === 'manual'
            ? 'Copy the sign-in link manually.'
            : ''}
      </span>
      {status === 'manual' && (
        <input
          className="pilot-invite-fallback"
          aria-label="Sign-in link"
          readOnly
          autoFocus
          value={new URL('/sign-in', window.location.origin).href}
          onFocus={(event) => event.currentTarget.select()}
        />
      )}
    </>
  );
}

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
  const dialog = useRef<HTMLDialogElement>(null);
  const message = useRef<HTMLParagraphElement>(null);
  const [email, setEmail] = useState(initialEmail);
  const invite = useMutation({
    mutationFn: (email: string) =>
      send<Invitation>('admin/invitations', 'POST', { email, send_email: emailOnApproval }),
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
    dialog.current?.showModal();
  }, []);
  useEffect(() => {
    if (feedback) message.current?.focus();
  }, [feedback]);

  return (
    <dialog
      ref={dialog}
      className="feedback-dialog pilot-invite-dialog"
      aria-labelledby="pilot-invite-title"
      onCancel={(event) => {
        if (invite.isPending) event.preventDefault();
      }}
      onClose={onClose}
    >
      <h2 id="pilot-invite-title">Invite user</h2>
      {feedback ? (
        <>
          <p ref={message} tabIndex={-1}>
            <strong>{feedback.email}</strong>
            {inviteMessages[feedback.status]}
          </p>
          <div className="application-actions">
            <button type="button" className="quiet" onClick={() => dialog.current?.close()}>
              Done
            </button>
            {feedback.status === 'already_joined' && <CopyInviteLink />}
            {feedback.status === 'blocked' && (
              <button
                type="button"
                onClick={() => {
                  dialog.current?.close();
                  onViewWorkspace(feedback.workspace_id, feedback.email);
                }}
              >
                View workspace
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
          <p>Enter the email address they use to sign in with Google.</p>
          <label>
            Google account email{' '}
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
              {invite.error.message}
            </p>
          )}
          <div className="application-actions">
            <button
              type="button"
              className="quiet"
              disabled={invite.isPending}
              onClick={() => dialog.current?.close()}
            >
              Cancel
            </button>
            <button type="submit" disabled={invite.isPending}>
              {invite.isPending
                ? 'Approving…'
                : emailOnApproval
                  ? 'Approve and email'
                  : 'Create invitation'}
            </button>
          </div>
        </form>
      )}
    </dialog>
  );
}

export function PilotAdmin() {
  const client = useQueryClient();
  const { data, error, isPending, refetch } = useQuery({
    queryKey: adminQueryKey,
    queryFn: async ({ signal }): Promise<AdminData> => {
      const overview = await api<AdminOverview>(adminQueryKey[0], { signal });
      let invitations = overview.pending_invitations;
      if (invitations === undefined) {
        // The web service can finish deploying before the API.
        const cached = client.getQueryData<AdminData>(adminQueryKey);
        const joined = new Set(overview.workspaces.map((workspace) => workspace.email));
        invitations = (cached?.pending_invitations ?? []).filter((email) => !joined.has(email));
      }
      return {
        ...overview,
        pending_invitations: invitations,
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
  const [savedInvite, setSavedInvite] = useState<Invitation>();
  const [inviteEmail, setInviteEmail] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const actionButton = useRef<HTMLButtonElement | null>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const invitationsHeading = useRef<HTMLHeadingElement>(null);
  const requestsHeading = useRef<HTMLHeadingElement>(null);
  const decline = useMutation({
    mutationKey: declineInviteKey,
    mutationFn: (email: string) => send('admin/invite-requests/decline', 'POST', { email }),
    onSuccess: async (_, email) => {
      client.setQueryData<AdminData>(
        adminQueryKey,
        (current) =>
          current && {
            ...current,
            invite_requests: current.invite_requests?.filter((request) => request.email !== email),
          },
      );
      requestsHeading.current?.focus({ preventScroll: true });
      await client.invalidateQueries({ queryKey: adminQueryKey });
    },
  });
  const emailInvite = useMutation({
    mutationKey: sendInviteKey,
    mutationFn: (email: string) =>
      send<Invitation>('admin/invitations', 'POST', { email, send_email: true }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: adminQueryKey });
      invitationsHeading.current?.focus({ preventScroll: true });
    },
  });
  const decliningEmails = useMutationState({
    filters: { mutationKey: declineInviteKey, status: 'pending' },
    select: (mutation) => mutation.state.variables,
  });
  const sendingEmails = useMutationState({
    filters: { mutationKey: sendInviteKey, status: 'pending' },
    select: (mutation) => mutation.state.variables,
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

  useEffect(() => {
    if (pending) dialog.current?.showModal();
  }, [pending]);

  useEffect(() => {
    if (savedInvite) invitationsHeading.current?.focus();
  }, [savedInvite]);

  const query = search.trim().toLowerCase();
  const invitations = data?.pending_invitations ?? [];
  const emailed = data?.emailed_invitations && new Set(data.emailed_invitations);
  const failedEmail = [emailInvite.data, savedInvite].find(
    (result) =>
      result?.status === 'ready' &&
      result.email_sent === false &&
      invitations.includes(result.email) &&
      !emailed?.has(result.email),
  );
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
        <h1 id="pilot-admin-title">Pilot workspaces</h1>
        {data && (
          <button type="button" onClick={() => setInviteEmail('')}>
            Invite user
          </button>
        )}
      </header>
      {inviteEmail !== null && (
        <InviteUser
          initialEmail={inviteEmail}
          onClose={() => setInviteEmail(null)}
          emailOnApproval={Boolean(emailed) && !data?.at_capacity}
          onSaved={(result) => {
            client.setQueryData<AdminData>(
              adminQueryKey,
              (current) =>
                current && {
                  ...current,
                  pending_invitations: [...new Set([result.email, ...current.pending_invitations])],
                  emailed_invitations:
                    result.status === 'ready' && result.email_sent
                      ? [...new Set([result.email, ...(current.emailed_invitations ?? [])])]
                      : current.emailed_invitations,
                  invite_requests: current.invite_requests?.filter(
                    (request) => request.email !== result.email,
                  ),
                  at_capacity: result.status === 'waiting_for_capacity',
                },
            );
            setSavedInvite(result);
            void client.invalidateQueries({ queryKey: adminQueryKey });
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
          Loading workspaces…
        </p>
      )}
      {error && (
        <div className="error" role="alert">
          {error.message}{' '}
          <button className="quiet" type="button" onClick={() => refetch()}>
            Retry
          </button>
        </div>
      )}
      {data && (
        <>
          <dl className="pilot-admin-limits">
            <div>
              <dt>Workspaces</dt>
              <dd>
                {limit(data.workspaces.length, data.workspace_limit)}
                {data.workspace_limit === null && <small>Invite-only</small>}
              </dd>
            </div>
            <div>
              <dt>OpenAI calls today</dt>
              <dd>{limit(data.providers.openai.calls, data.providers.openai.limit)}</dd>
            </div>
            <div>
              <dt>Exa calls today</dt>
              <dd>{limit(data.providers.exa.calls, data.providers.exa.limit)}</dd>
            </div>
          </dl>
          {data.invite_requests && (
            <section
              className="panel pilot-invite-requests"
              aria-labelledby="invite-requests-title"
            >
              <h2 id="invite-requests-title" ref={requestsHeading} tabIndex={-1}>
                Invite requests
              </h2>
              {decline.isSuccess && <p role="status">Request declined.</p>}
              {decline.error && (
                <div className="error" role="alert">
                  {decline.error.message}
                </div>
              )}
              {data.invite_requests.length === 0 ? (
                <p>No pending requests.</p>
              ) : (
                <ul className="pilot-invite-list">
                  {data.invite_requests.map(({ email, requested_at }) => {
                    const isDeclining = decliningEmails.includes(email);
                    return (
                      <li key={email}>
                        <div>
                          <strong>{email}</strong>
                          <time dateTime={requested_at}>{date.format(new Date(requested_at))}</time>
                        </div>
                        <div className="pilot-invite-actions">
                          <button
                            className="quiet"
                            type="button"
                            aria-label={`Invite ${email}`}
                            aria-disabled={isDeclining || undefined}
                            onClick={() => {
                              if (!isDeclining) setInviteEmail(email);
                            }}
                          >
                            Invite
                          </button>
                          {emailed && (
                            <button
                              className="quiet"
                              type="button"
                              aria-label={`Decline ${email}`}
                              disabled={isDeclining}
                              onClick={() => decline.mutate(email)}
                            >
                              {isDeclining ? 'Declining…' : 'Decline'}
                            </button>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          )}
          {invitations.length > 0 && (
            <section
              className="panel pilot-pending-invitations"
              aria-labelledby="pending-invitations-title"
            >
              <h2 id="pending-invitations-title" ref={invitationsHeading} tabIndex={-1}>
                Pending invitations
              </h2>
              {emailInvite.error && (
                <p className="error" role="alert">
                  {emailInvite.error.message}
                </p>
              )}
              {failedEmail && (
                <p className="error" role="alert">
                  Rolewatch couldn’t email <strong>{failedEmail.email}</strong>. Try again or copy
                  the invite link.
                </p>
              )}
              <ul className="pilot-invite-list">
                {invitations.map((email) => {
                  const isSending = sendingEmails.includes(email);
                  return (
                    <li key={email}>
                      <div>
                        <span>{email}</span>
                        {emailed && (
                          <small>{emailed.has(email) ? 'Email sent' : 'Email not sent'}</small>
                        )}
                      </div>
                      {emailed && !emailed.has(email) && !data.at_capacity && (
                        <button
                          type="button"
                          className="quiet"
                          aria-label={`Send email to ${email}`}
                          disabled={isSending}
                          onClick={() => emailInvite.mutate(email)}
                        >
                          {isSending ? 'Sending…' : 'Send email'}
                        </button>
                      )}
                    </li>
                  );
                })}
              </ul>
              {data.at_capacity ? (
                <p>The pilot is full. Share the link when a slot opens.</p>
              ) : (
                <div className="pilot-invite-actions">
                  <CopyInviteLink />
                </div>
              )}
            </section>
          )}
          <div className="pilot-admin-filters">
            <label>
              Find an account{' '}
              <input
                ref={searchInput}
                type="search"
                value={search}
                placeholder="Email or WorkOS ID"
                onChange={(event) => setSearch(event.target.value)}
              />
            </label>
            <label>
              <span id="pilot-admin-status">Status</span>
              <select
                aria-labelledby="pilot-admin-status"
                value={filter}
                onChange={(event) => setFilter(event.target.value)}
              >
                <option value="all">All</option>
                <option value="active">Active</option>
                <option value="blocked">Blocked</option>
              </select>
            </label>
            <p role="status">{count(rows.length, 'workspace')}</p>
          </div>
          {rows.length === 0 ? (
            <p className="panel">No workspaces match.</p>
          ) : (
            <div className="pilot-admin-table">
              <table
                aria-label="Workspace activity and provider usage"
                aria-describedby="pilot-admin-note"
                role="table"
              >
                <thead role="rowgroup">
                  <tr role="row">
                    <th scope="col" role="columnheader">
                      Account
                    </th>
                    <th scope="col" role="columnheader">
                      Joined
                    </th>
                    <th scope="col" role="columnheader">
                      Last active
                    </th>
                    <th scope="col" role="columnheader">
                      First search
                    </th>
                    <th scope="col" role="columnheader">
                      Applications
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
                      <tr role="row">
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
                          {row.blocked_at ? (
                            <small className="pilot-admin-blocked">Blocked</small>
                          ) : (
                            <small>Active</small>
                          )}
                        </th>
                        <td role="cell" data-label="Joined">
                          {row.joined_at ? (
                            <time dateTime={row.joined_at}>
                              {date.format(new Date(row.joined_at))}
                            </time>
                          ) : (
                            'Unknown'
                          )}
                        </td>
                        <td role="cell" data-label="Last active">
                          {row.last_activity_at ? (
                            <time dateTime={row.last_activity_at}>
                              {dateTime.format(new Date(row.last_activity_at))}
                            </time>
                          ) : (
                            'Unrecorded'
                          )}
                        </td>
                        <td role="cell" data-label="First search">
                          {row.first_search ? (
                            <>
                              {phases[row.first_search.phase] ?? row.first_search.phase}
                              <small>
                                {number.format(row.first_search.matches)}{' '}
                                {row.first_search.matches === 1 ? 'match' : 'matches'}
                              </small>
                            </>
                          ) : (
                            'Not started'
                          )}
                        </td>
                        <td role="cell" data-label="Applications">
                          {number.format(row.applications)}
                        </td>
                        <td role="cell" data-label="OpenAI">
                          {number.format(row.input_tokens)} in · {number.format(row.output_tokens)}{' '}
                          out
                          <small>{count(row.openai_calls, 'call')}</small>
                        </td>
                        <td role="cell" data-label="Exa">
                          {count(row.exa_calls, 'call')}
                          {row.exa_estimated_dollars !== null && (
                            <small>{dollars.format(row.exa_estimated_dollars)} estimated</small>
                          )}
                        </td>
                      </tr>
                      {selected === row.id && (
                        <tr className="pilot-admin-detail" role="row" id={`workspace-${row.id}`}>
                          <td colSpan={7} role="cell">
                            <dl>
                              <div>
                                <dt>WorkOS ID</dt>
                                <dd>{row.auth_subject}</dd>
                              </div>
                              <div>
                                <dt>Latest search</dt>
                                <dd>
                                  {row.latest_search ? (
                                    <>
                                      {phases[row.latest_search.phase] ?? row.latest_search.phase} ·{' '}
                                      <time dateTime={row.latest_search.created_at}>
                                        {dateTime.format(new Date(row.latest_search.created_at))}
                                      </time>
                                    </>
                                  ) : (
                                    'Not started'
                                  )}
                                </dd>
                              </div>
                              {row.last_admin_action && (
                                <div>
                                  <dt>{row.last_admin_action.blocked ? 'Blocked' : 'Unblocked'}</dt>
                                  <dd>
                                    {row.last_admin_action.reason}
                                    <small>
                                      {dateTime.format(new Date(row.last_admin_action.recorded_at))}{' '}
                                      by {row.last_admin_action.admin_subject}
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
                                {row.blocked_at ? 'Unblock workspace' : 'Block workspace'}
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
          <p id="pilot-admin-note">
            Times and daily limits use UTC. Rows show lifetime metered usage. Activity records
            sign-ins and successful actions.
          </p>
        </>
      )}
      <dialog
        ref={dialog}
        className="feedback-dialog"
        aria-labelledby="pilot-admin-action"
        onClose={() => {
          setPending(undefined);
          (actionButton.current?.isConnected ? actionButton.current : searchInput.current)?.focus();
        }}
        onCancel={(event) => {
          if (change.isPending) event.preventDefault();
        }}
      >
        {pending && (
          <form
            onSubmit={(event) => {
              event.preventDefault();
              change.mutate({ row: pending, reason: reason.trim() });
            }}
          >
            <h2 id="pilot-admin-action">
              {pending.blocked_at ? 'Unblock workspace?' : 'Block workspace?'}
            </h2>
            <p>{pending.email ?? pending.auth_subject}</p>
            <p>
              {pending.blocked_at
                ? 'The workspace can sign in and run searches again.'
                : 'This account loses access and the worker stops starting paid requests for it.'}
            </p>
            <label>
              Reason{' '}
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
                {change.error.message}
              </p>
            )}
            <div className="application-actions">
              <button
                type="button"
                className="quiet"
                disabled={change.isPending}
                onClick={() => dialog.current?.close()}
              >
                Cancel
              </button>
              <button type="submit" disabled={change.isPending || !reason.trim()}>
                {pending.blocked_at ? 'Unblock workspace' : 'Block workspace'}
              </button>
            </div>
          </form>
        )}
      </dialog>
    </section>
  );
}
