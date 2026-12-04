import { useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, apiQuery, send } from '../lib/api-client';
import { RetryAlert } from './workflow-feedback';

type CompanySettingsData = {
  watched: { id: string; name: string; url: string }[];
  blocked: string[];
};

export function CompanySettings({ children }: { children?: ReactNode }) {
  const queryClient = useQueryClient();
  const {
    data: settings,
    error: loadError,
    refetch,
  } = useQuery(apiQuery<CompanySettingsData>('companies'));
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [blockedName, setBlockedName] = useState('');
  const change = useMutation({
    mutationFn: ({
      perform,
    }: {
      section: 'watch' | 'block';
      row?: string;
      perform: () => Promise<unknown>;
    }) => perform(),
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: ['companies'] }),
        queryClient.invalidateQueries({ queryKey: ['jobs'] }),
      ]),
  });
  const busy = change.isPending;
  function matchesAction(section: 'watch' | 'block', row?: string) {
    return change.variables?.section === section && change.variables.row === row;
  }

  return (
    <div id="companies" className="company-settings">
      {loadError && <RetryAlert error={loadError.message} onRetry={() => void refetch()} />}
      {!settings && !loadError && <p role="status">Loading companies…</p>}
      <section className="preferences-group" aria-labelledby="watch-heading">
        <h2 id="watch-heading">Companies to watch</h2>
        {settings && (
          <>
            <p>
              Paste a job board URL or a posting from that board. Rolewatch checks the whole board
              on each search. Supported boards include Greenhouse, Lever, and Ashby.
            </p>
            <form
              className="add-input"
              data-pending-action={busy || undefined}
              onChange={() => {
                if (!busy) change.reset();
              }}
              onSubmit={(event) => {
                event.preventDefault();
                if (busy) return;
                change.mutate({
                  section: 'watch',
                  perform: async () => {
                    await send('companies/watch', 'POST', { name, url });
                    setName('');
                    setUrl('');
                  },
                });
              }}
            >
              <label>
                Company name
                <input
                  value={name}
                  readOnly={busy}
                  maxLength={120}
                  required
                  onChange={(event) => setName(event.target.value)}
                />
              </label>
              <label>
                Careers or job URL
                <input
                  type="url"
                  maxLength={1000}
                  value={url}
                  readOnly={busy}
                  required
                  onChange={(event) => setUrl(event.target.value)}
                />
              </label>
              <button disabled={busy} aria-busy={(busy && matchesAction('watch')) || undefined}>
                Watch company
              </button>
            </form>
            {matchesAction('watch') && change.error && (
              <div className="error" role="alert">
                {change.error.message}
              </div>
            )}
            {settings.watched.length ? (
              <ul className="company-list" data-pending-action={busy || undefined}>
                {settings.watched.map((company) => (
                  <li key={company.id}>
                    <span>{company.name}</span>
                    <button
                      type="button"
                      className="quiet"
                      disabled={busy}
                      aria-busy={(busy && matchesAction('watch', company.id)) || undefined}
                      aria-label={`Stop watching ${company.name}`}
                      onClick={() =>
                        change.mutate({
                          section: 'watch',
                          row: company.id,
                          perform: () => api(`sources/${company.id}`, { method: 'DELETE' }),
                        })
                      }
                    >
                      Remove
                    </button>
                    {matchesAction('watch', company.id) && change.error && (
                      <div className="error" role="alert">
                        {change.error.message}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <p>No job boards watched.</p>
            )}
          </>
        )}
        {children}
      </section>
      {settings && (
        <section className="preferences-group" aria-labelledby="avoid-heading">
          <h2 id="avoid-heading">Companies to avoid</h2>
          <p>
            Enter the company name as it appears on the posting to hide its jobs from the Job inbox
            and Screened out.
          </p>
          <form
            className="add-input"
            data-pending-action={busy || undefined}
            onChange={() => {
              if (!busy) change.reset();
            }}
            onSubmit={(event) => {
              event.preventDefault();
              if (busy) return;
              change.mutate({
                section: 'block',
                perform: async () => {
                  await send('companies/block', 'PUT', { name: blockedName, blocked: true });
                  setBlockedName('');
                },
              });
            }}
          >
            <label>
              Company to avoid
              <input
                value={blockedName}
                readOnly={busy}
                maxLength={200}
                required
                onChange={(event) => setBlockedName(event.target.value)}
              />
            </label>
            <button disabled={busy} aria-busy={(busy && matchesAction('block')) || undefined}>
              Avoid company
            </button>
          </form>
          {matchesAction('block') && change.error && (
            <div className="error" role="alert">
              {change.error.message}
            </div>
          )}
          {settings.blocked.length ? (
            <ul className="company-list" data-pending-action={busy || undefined}>
              {settings.blocked.map((company) => (
                <li key={company}>
                  <span>{company}</span>
                  <button
                    type="button"
                    className="quiet"
                    disabled={busy}
                    aria-busy={(busy && matchesAction('block', company)) || undefined}
                    aria-label={`Stop avoiding ${company}`}
                    onClick={() =>
                      change.mutate({
                        section: 'block',
                        row: company,
                        perform: () =>
                          send('companies/block', 'PUT', { name: company, blocked: false }),
                      })
                    }
                  >
                    Remove
                  </button>
                  {matchesAction('block', company) && change.error && (
                    <div className="error" role="alert">
                      {change.error.message}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p>No companies to avoid.</p>
          )}
        </section>
      )}
    </div>
  );
}
