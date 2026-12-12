import { useLocale, useT } from './locale-provider';
import { settingsMessages } from '../lib/settings-messages';
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, invalidateJobs, send } from '../lib/api-client';
import type { CoveredCompany } from '../lib/types';
import { ErrorAlert, RetryAlert } from './workflow-feedback';

type CompanySettingsData = { cover: CoveredCompany[]; blocked: string[] };
type Section = 'cover' | 'page' | 'block';

export function CompanySettings() {
  const t = useT(settingsMessages);
  const number = new Intl.NumberFormat(useLocale());
  const queryClient = useQueryClient();
  const {
    data: settings,
    error: loadError,
    refetch,
  } = useQuery(apiQuery<CompanySettingsData>('companies'));
  const [name, setName] = useState('');
  const [pages, setPages] = useState<Record<string, string>>({});
  const [blockedName, setBlockedName] = useState('');
  const change = useMutation({
    mutationFn: ({
      perform,
    }: {
      section: Section;
      row?: string;
      perform: () => Promise<unknown>;
    }) => perform(),
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: ['companies'] }),
        invalidateJobs(queryClient),
      ]),
  });
  const busy = change.isPending;
  function matchesAction(section: Section, row?: string) {
    return change.variables?.section === section && change.variables.row === row;
  }
  function failure(section: Section, row?: string) {
    return (
      matchesAction(section, row) && change.error && <ErrorAlert message={change.error.message} />
    );
  }
  function removeButton(
    section: Section,
    row: string,
    label: string,
    remove: () => Promise<unknown>,
  ) {
    return (
      <button
        type="button"
        className="quiet"
        disabled={busy}
        aria-busy={(busy && matchesAction(section, row)) || undefined}
        aria-label={label}
        onClick={() => change.mutate({ section, row, perform: remove })}
      >
        {t('Remove')}
      </button>
    );
  }
  function coverage({ state, open_jobs: jobs, inbox_jobs: inbox }: CoveredCompany) {
    if (state === 'looking') return t('Looking for their careers page');
    if (state === 'not_found')
      return t(
        'Couldn’t find a careers page Rolewatch can read. Paste it if you know where they post jobs.',
      );
    const open = t(jobs === 1 ? '1 open job' : '{count} open jobs', { count: number.format(jobs) });
    const matched = inbox
      ? t(inbox === 1 ? '1 in your inbox' : '{count} in your inbox', {
          count: number.format(inbox),
        })
      : t('none match yet');
    return t('Covered · {open}, {matched}', { open, matched });
  }

  return (
    <div id="companies" className="company-settings">
      {loadError && <RetryAlert error={loadError.message} onRetry={() => void refetch()} />}
      {!settings && !loadError && <p role="status">{t('Loading companies…')}</p>}
      {settings && (
        <section className="preferences-group" aria-labelledby="cover-heading">
          <h2 id="cover-heading">{t('Companies to cover')}</h2>
          <p>
            {t(
              'Name a company you’d like to work for. Rolewatch finds its careers page and adds its jobs to the ones it checks for you. Changes apply right away.',
            )}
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
                section: 'cover',
                perform: async () => {
                  await send('companies/cover', 'PUT', { name, covered: true });
                  setName('');
                },
              });
            }}
          >
            <label>
              {t('Company name')}
              <input
                value={name}
                readOnly={busy}
                maxLength={120}
                required
                onChange={(event) => setName(event.target.value)}
              />
            </label>
            <button disabled={busy} aria-busy={(busy && matchesAction('cover')) || undefined}>
              {t('Add company')}
            </button>
          </form>
          {failure('cover')}
          {settings.cover.length ? (
            <ul className="company-list" data-pending-action={busy || undefined}>
              {settings.cover.map((company) => (
                <li key={company.key} className="covered-company">
                  <span className="covered-company-name">{company.name}</span>
                  {removeButton(
                    'cover',
                    company.name,
                    t('Stop covering {name}', { name: company.name }),
                    () =>
                      send('companies/cover', 'PUT', {
                        key: company.key,
                        name: company.name,
                        covered: false,
                      }),
                  )}
                  <span className="covered-company-state" data-state={company.state}>
                    {coverage(company)}
                  </span>
                  {company.state === 'not_found' && (
                    <form
                      className="add-input"
                      onSubmit={(event) => {
                        event.preventDefault();
                        if (busy) return;
                        change.mutate({
                          section: 'page',
                          row: company.name,
                          perform: async () => {
                            await send('companies/cover', 'PUT', {
                              key: company.key,
                              name: company.name,
                              url: pages[company.name],
                              covered: true,
                            });
                            setPages((current) => ({ ...current, [company.name]: '' }));
                          },
                        });
                      }}
                    >
                      <input
                        type="url"
                        maxLength={1000}
                        required
                        readOnly={busy}
                        value={pages[company.name] ?? ''}
                        aria-label={t('{name} careers page URL', { name: company.name })}
                        placeholder={t('Paste their careers or job board URL')}
                        onChange={(event) => {
                          if (!busy) change.reset();
                          setPages({ ...pages, [company.name]: event.target.value });
                        }}
                      />
                      <button
                        className="quiet"
                        disabled={busy}
                        aria-busy={(busy && matchesAction('page', company.name)) || undefined}
                      >
                        {t('Use this page')}
                      </button>
                    </form>
                  )}
                  {failure('cover', company.name)}
                  {failure('page', company.name)}
                </li>
              ))}
            </ul>
          ) : (
            <p>{t('No companies to cover yet.')}</p>
          )}
        </section>
      )}
      {settings && (
        <section className="preferences-group" aria-labelledby="avoid-heading">
          <h2 id="avoid-heading">{t('Companies to avoid')}</h2>
          <p>
            {t(
              'Enter the company name as it appears on the posting to hide its jobs from the Job inbox and Screened out.',
            )}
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
              {t('Company to avoid')}
              <input
                value={blockedName}
                readOnly={busy}
                maxLength={200}
                required
                onChange={(event) => setBlockedName(event.target.value)}
              />
            </label>
            <button disabled={busy} aria-busy={(busy && matchesAction('block')) || undefined}>
              {t('Avoid company')}
            </button>
          </form>
          {failure('block')}
          {settings.blocked.length ? (
            <ul className="company-list" data-pending-action={busy || undefined}>
              {settings.blocked.map((blocked) => (
                <li key={blocked}>
                  <span>{blocked}</span>
                  {removeButton(
                    'block',
                    blocked,
                    t('Stop avoiding {name}', { name: blocked }),
                    () => send('companies/block', 'PUT', { name: blocked, blocked: false }),
                  )}
                  {failure('block', blocked)}
                </li>
              ))}
            </ul>
          ) : (
            <p>{t('No companies to avoid.')}</p>
          )}
        </section>
      )}
    </div>
  );
}
