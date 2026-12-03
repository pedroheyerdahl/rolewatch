'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useRef, useState } from 'react';
import { apiQuery, send } from './api-client';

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
type AdminData = {
  workspaces: Workspace[];
  workspace_limit: number | null;
  providers: { openai: Usage; exa: Usage };
};

const adminQuery = apiQuery<AdminData>('admin/workspaces');
const date = new Intl.DateTimeFormat('en', { dateStyle: 'medium', timeZone: 'UTC' });
const dateTime = new Intl.DateTimeFormat('en', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });
const number = new Intl.NumberFormat('en');
const dollars = new Intl.NumberFormat('en', { style: 'currency', currency: 'USD', maximumFractionDigits: 4 });
const phases: Record<string, string> = {
  queued: 'Queued', collecting: 'Collecting', screening: 'Screening',
  ready: 'Complete', partial: 'Partial', error: 'Failed', cancelled: 'Cancelled',
};

function count(value: number, unit: string) {
  return `${number.format(value)} ${unit}${value === 1 ? '' : 's'}`;
}

function limit(used: number, cap: number | null) {
  return cap === null ? number.format(used) : `${number.format(used)} of ${number.format(cap)}`;
}

export function PilotAdmin() {
  const client = useQueryClient();
  const { data, error, isPending, refetch } = useQuery({ ...adminQuery, retry: false });
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [selected, setSelected] = useState<string>();
  const [pending, setPending] = useState<Workspace>();
  const [reason, setReason] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const actionButton = useRef<HTMLButtonElement | null>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const change = useMutation({
    mutationFn: ({ row, reason }: { row: Workspace; reason: string }) => send<{ blocked: boolean }>(
      `admin/workspaces/${row.id}`, 'PATCH', { blocked: !row.blocked_at, reason },
    ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: adminQuery.queryKey });
      dialog.current?.close();
    },
  });

  useEffect(() => {
    if (pending) dialog.current?.showModal();
  }, [pending]);

  const query = search.trim().toLowerCase();
  const rows = data?.workspaces.filter(row => (
    (filter === 'all' || (filter === 'blocked') === Boolean(row.blocked_at))
    && (row.email?.toLowerCase().includes(query) || row.auth_subject.toLowerCase().includes(query))
  )) ?? [];

  return <section className="pilot-admin" aria-labelledby="pilot-admin-title">
    <h1 id="pilot-admin-title">Pilot workspaces</h1>
    {isPending && <p className="panel" role="status">Loading workspaces…</p>}
    {error && <div className="error" role="alert">{error.message} <button className="quiet" type="button" onClick={() => refetch()}>Retry</button></div>}
    {data && <>
      <dl className="pilot-admin-limits">
        <div><dt>Workspaces</dt><dd>{limit(data.workspaces.length, data.workspace_limit)}
          {data.workspace_limit === null && <small>Invite-only</small>}</dd></div>
        <div><dt>OpenAI calls today</dt><dd>{limit(data.providers.openai.calls, data.providers.openai.limit)}</dd></div>
        <div><dt>Exa calls today</dt><dd>{limit(data.providers.exa.calls, data.providers.exa.limit)}</dd></div>
      </dl>
      <div className="pilot-admin-filters">
        <label>Find an account <input ref={searchInput} type="search" value={search} placeholder="Email or WorkOS ID"
          onChange={(event) => setSearch(event.target.value)} /></label>
        <label><span id="pilot-admin-status">Status</span><select aria-labelledby="pilot-admin-status" value={filter} onChange={(event) => setFilter(event.target.value)}>
          <option value="all">All</option><option value="active">Active</option><option value="blocked">Blocked</option>
        </select></label>
        <p role="status">{count(rows.length, 'workspace')}</p>
      </div>
      {rows.length === 0 ? <p className="panel">No workspaces match.</p> : <div className="pilot-admin-table">
        <table aria-label="Workspace activity and provider usage" aria-describedby="pilot-admin-note" role="table">
          <thead role="rowgroup"><tr role="row">
            <th scope="col" role="columnheader">Account</th>
            <th scope="col" role="columnheader">Joined</th>
            <th scope="col" role="columnheader">Last active</th>
            <th scope="col" role="columnheader">First search</th>
            <th scope="col" role="columnheader">Applications</th>
            <th scope="col" role="columnheader">OpenAI</th>
            <th scope="col" role="columnheader">Exa</th>
          </tr></thead>
          <tbody role="rowgroup">
            {rows.map(row => <Fragment key={row.id}><tr role="row">
              <th scope="row" role="rowheader">
                <button className="pilot-admin-account" type="button" aria-expanded={selected === row.id}
                  aria-controls={selected === row.id ? `workspace-${row.id}` : undefined}
                  onClick={() => setSelected(selected === row.id ? undefined : row.id)}>{row.email ?? row.auth_subject}</button>
                {row.blocked_at ? <small className="pilot-admin-blocked">Blocked</small> : <small>Active</small>}
              </th>
              <td role="cell" data-label="Joined">
                {row.joined_at ? <time dateTime={row.joined_at}>{date.format(new Date(row.joined_at))}</time> : 'Unknown'}
              </td>
              <td role="cell" data-label="Last active">
                {row.last_activity_at ? <time dateTime={row.last_activity_at}>{dateTime.format(new Date(row.last_activity_at))}</time> : 'Unrecorded'}
              </td>
              <td role="cell" data-label="First search">
                {row.first_search ? <>
                  {phases[row.first_search.phase] ?? row.first_search.phase}
                  <small>{number.format(row.first_search.matches)} {row.first_search.matches === 1 ? 'match' : 'matches'}</small>
                </> : 'Not started'}
              </td>
              <td role="cell" data-label="Applications">{number.format(row.applications)}</td>
              <td role="cell" data-label="OpenAI">
                {number.format(row.input_tokens)} in · {number.format(row.output_tokens)} out
                <small>{count(row.openai_calls, 'call')}</small>
              </td>
              <td role="cell" data-label="Exa">
                {count(row.exa_calls, 'call')}
                {row.exa_estimated_dollars !== null && <small>{dollars.format(row.exa_estimated_dollars)} estimated</small>}
              </td>
            </tr>{selected === row.id && <tr className="pilot-admin-detail" role="row" id={`workspace-${row.id}`}>
              <td colSpan={7} role="cell">
                <dl>
                  <div><dt>WorkOS ID</dt><dd>{row.auth_subject}</dd></div>
                  <div><dt>Latest search</dt><dd>{row.latest_search ? <>
                    {phases[row.latest_search.phase] ?? row.latest_search.phase} · <time dateTime={row.latest_search.created_at}>
                      {dateTime.format(new Date(row.latest_search.created_at))}
                    </time>
                  </> : 'Not started'}</dd></div>
                  {row.last_admin_action && <div><dt>{row.last_admin_action.blocked ? 'Blocked' : 'Unblocked'}</dt>
                    <dd>{row.last_admin_action.reason}
                      <small>{dateTime.format(new Date(row.last_admin_action.recorded_at))} by {row.last_admin_action.admin_subject}</small>
                    </dd>
                  </div>}
                </dl>
                {!row.is_self && <button className="quiet" type="button" onClick={(event) => {
                  actionButton.current = event.currentTarget;
                  change.reset();
                  setReason('');
                  setPending(row);
                }}>{row.blocked_at ? 'Unblock workspace' : 'Block workspace'}</button>}
              </td>
            </tr>}</Fragment>)}
          </tbody>
        </table>
      </div>}
      <p id="pilot-admin-note">Times and daily limits use UTC. Rows show lifetime metered usage. Activity records sign-ins and successful actions.</p>
    </>}
    <dialog ref={dialog} className="feedback-dialog" aria-labelledby="pilot-admin-action" onClose={() => {
      setPending(undefined);
      (actionButton.current?.isConnected ? actionButton.current : searchInput.current)?.focus();
    }} onCancel={(event) => { if (change.isPending) event.preventDefault(); }}>
      {pending && <form onSubmit={(event) => {
        event.preventDefault();
        change.mutate({ row: pending, reason: reason.trim() });
      }}>
        <h2 id="pilot-admin-action">{pending.blocked_at ? 'Unblock workspace?' : 'Block workspace?'}</h2>
        <p>{pending.email ?? pending.auth_subject}</p>
        <p>{pending.blocked_at ? 'The workspace can sign in and run searches again.'
          : 'This account loses access and the worker stops starting paid requests for it.'}</p>
        <label>Reason <textarea required maxLength={280} value={reason} rows={3}
          onChange={(event) => setReason(event.target.value)} /></label>
        {change.error && <p className="error" role="alert">{change.error.message}</p>}
        <div className="application-actions">
          <button type="button" className="quiet" disabled={change.isPending} onClick={() => dialog.current?.close()}>Cancel</button>
          <button type="submit" disabled={change.isPending || !reason.trim()}>
            {pending.blocked_at ? 'Unblock workspace' : 'Block workspace'}
          </button>
        </div>
      </form>}
    </dialog>
  </section>;
}
