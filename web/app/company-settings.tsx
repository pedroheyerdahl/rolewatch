import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, apiQuery, send } from './api-client';

type CompanySettingsData = {
  watched: { id: string; name: string; url: string }[];
  blocked: string[];
};

export function CompanySettings() {
  const queryClient = useQueryClient();
  const { data: settings, error: loadError, refetch } = useQuery(apiQuery<CompanySettingsData>('companies'));
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [blockedName, setBlockedName] = useState('');
  const change = useMutation({
    mutationFn: ({ action }: { section: 'watch' | 'block'; row?: string; action: () => Promise<unknown> }) => action(),
    onSuccess: () => Promise.all([
      queryClient.invalidateQueries({ queryKey: ['companies'] }),
      queryClient.invalidateQueries({ queryKey: ['jobs'] }),
    ]),
  });
  const busy = change.isPending;
  const error = loadError;

  return <section className="page-section company-settings">
    {error && <div className="error" role="alert">{error.message}<button type="button" className="quiet" onClick={() => void refetch()}>Retry</button></div>}
    {!settings && !error && <p role="status">Loading companies…</p>}
    {settings && <>
      <section className="criteria-group" aria-labelledby="watch-heading">
        <h2 id="watch-heading">Companies to watch</h2>
        <p>Paste a job board URL or a posting from that board. Rolewatch checks the whole board on each search. Supported boards include Greenhouse, Lever, and Ashby.</p>
        <form className="brief-add" onChange={() => { if (!busy) change.reset(); }} onSubmit={event => {
          event.preventDefault();
          change.mutate({ section: 'watch', action: async () => {
            await send('companies/watch', 'POST', { name, url });
            setName('');
            setUrl('');
          } });
        }}>
          <label>Company name<input value={name} maxLength={120} required onChange={event => setName(event.target.value)} /></label>
          <label>Careers or job URL<input type="url" maxLength={1000} value={url} required onChange={event => setUrl(event.target.value)} /></label>
          <button disabled={busy}>Watch company</button>
        </form>
        {change.variables?.section === 'watch' && !change.variables.row && change.error && <div className="error" role="alert">{change.error.message}</div>}
        {settings.watched.length ? <ul className="company-list">{settings.watched.map(company => <li key={company.id}>
          <span>{company.name}</span>
          <button type="button" className="quiet" disabled={busy} aria-label={`Stop watching ${company.name}`}
            onClick={() => change.mutate({ section: 'watch', row: company.id, action: () => api(`sources/${company.id}`, { method: 'DELETE' }) })}>Remove</button>
          {change.variables?.section === 'watch' && change.variables.row === company.id && change.error &&
            <div className="error" role="alert">{change.error.message}</div>}
        </li>)}</ul> : <p>No companies on your watchlist.</p>}
      </section>
      <section className="criteria-group" aria-labelledby="block-heading">
        <h2 id="block-heading">Companies to block</h2>
        <p>Enter the company name as it appears on the posting to hide its jobs from the Job inbox and Screened out.</p>
        <form className="brief-add" onChange={() => { if (!busy) change.reset(); }} onSubmit={event => {
          event.preventDefault();
          change.mutate({ section: 'block', action: async () => {
            await send('companies/block', 'PUT', { name: blockedName, blocked: true });
            setBlockedName('');
          } });
        }}>
          <label>Company to block<input value={blockedName} maxLength={200} required
            onChange={event => setBlockedName(event.target.value)} /></label>
          <button disabled={busy}>Block company</button>
        </form>
        {change.variables?.section === 'block' && !change.variables.row && change.error && <div className="error" role="alert">{change.error.message}</div>}
        {settings.blocked.length ? <ul className="company-list">{settings.blocked.map(company => <li key={company}>
          <span>{company}</span>
          <button type="button" className="quiet" disabled={busy} aria-label={`Unblock ${company}`}
            onClick={() => change.mutate({ section: 'block', row: company, action: () => send('companies/block', 'PUT', { name: company, blocked: false }) })}>Unblock</button>
          {change.variables?.section === 'block' && change.variables.row === company && change.error &&
            <div className="error" role="alert">{change.error.message}</div>}
        </li>)}</ul> : <p>No blocked companies.</p>}
      </section>
    </>}
  </section>;
}
