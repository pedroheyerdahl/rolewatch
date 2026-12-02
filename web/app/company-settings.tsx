import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, send } from './api-client';

type CompanySettingsData = {
  watched: { id: string; name: string; url: string }[];
  blocked: string[];
};

export function CompanySettings() {
  const queryClient = useQueryClient();
  const { data: settings, error: loadError } = useQuery({
    queryKey: ['companies'],
    queryFn: ({ signal }) => api<CompanySettingsData>('companies', { signal }),
  });
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [blockedName, setBlockedName] = useState('');
  const change = useMutation({
    mutationFn: (action: () => Promise<unknown>) => action(),
    onSuccess: () => Promise.all([
      queryClient.invalidateQueries({ queryKey: ['companies'] }),
      queryClient.invalidateQueries({ queryKey: ['jobs'] }),
    ]),
  });
  const busy = change.isPending;
  const error = change.error ?? loadError;

  return <section className="page-section company-settings">
    {error && <p role="alert">{error.message}</p>}
    {!settings && !error && <p role="status">Loading companies…</p>}
    {settings && <>
      <section className="criteria-group" aria-labelledby="watch-heading">
        <h2 id="watch-heading">Companies to watch</h2>
        <p>Rolewatch checks these job boards each time it searches. Add a supported careers page or a job link from it.</p>
        <form className="brief-add" onSubmit={event => {
          event.preventDefault();
          change.mutate(async () => {
            await send('companies/watch', 'POST', { name, url });
            setName('');
            setUrl('');
          });
        }}>
          <label>Company name<input value={name} maxLength={120} required onChange={event => setName(event.target.value)} /></label>
          <label>Careers or job URL<input type="url" maxLength={1000} value={url} required onChange={event => setUrl(event.target.value)} /></label>
          <button disabled={busy}>Watch company</button>
        </form>
        {settings.watched.length ? <ul className="company-list">{settings.watched.map(company => <li key={company.id}>
          <span>{company.name}</span>
          <button type="button" className="quiet" disabled={busy} aria-label={`Stop watching ${company.name}`}
            onClick={() => change.mutate(() => api(`sources/${company.id}`, { method: 'DELETE' }))}>Remove</button>
        </li>)}</ul> : <p>No companies on your watchlist.</p>}
      </section>
      <section className="criteria-group" aria-labelledby="block-heading">
        <h2 id="block-heading">Companies to block</h2>
        <p>Use the company name as it appears on its jobs. Blocked companies are removed from your review queues.</p>
        <form className="brief-add" onSubmit={event => {
          event.preventDefault();
          change.mutate(async () => {
            await send('companies/block', 'PUT', { name: blockedName, blocked: true });
            setBlockedName('');
          });
        }}>
          <label>Company to block<input value={blockedName} maxLength={200} required
            onChange={event => setBlockedName(event.target.value)} /></label>
          <button disabled={busy}>Block company</button>
        </form>
        {settings.blocked.length ? <ul className="company-list">{settings.blocked.map(company => <li key={company}>
          <span>{company}</span>
          <button type="button" className="quiet" disabled={busy} aria-label={`Unblock ${company}`}
            onClick={() => change.mutate(() => send('companies/block', 'PUT', { name: company, blocked: false }))}>Unblock</button>
        </li>)}</ul> : <p>No blocked companies.</p>}
      </section>
    </>}
  </section>;
}
