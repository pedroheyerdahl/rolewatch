import { useT } from './locale-provider';
import { settingsMessages } from '../lib/settings-messages';
import { useId } from 'react';
import type { Credential, WorkRole } from '../lib/types';

function ResumeQuotes({ quotes }: { quotes?: string[] }) {
  const t = useT(settingsMessages);
  if (!quotes?.length) return null;
  return (
    <details>
      <summary>{t('Original résumé wording')}</summary>
      <ul>
        {quotes.map((quote) => (
          <li key={quote}>{quote}</li>
        ))}
      </ul>
    </details>
  );
}

export function WorkHistory({
  roles,
  onChange,
  sourceQuotes,
}: {
  roles: WorkRole[];
  onChange: (roles: WorkRole[]) => void;
  sourceQuotes?: Record<string, string[]>;
}) {
  const t = useT(settingsMessages);
  const headingId = useId();
  function edit(id: string, change: Partial<WorkRole>) {
    onChange(roles.map((row) => (row.id === id ? { ...row, ...change } : row)));
  }
  return (
    <section className="profile-records" aria-labelledby={headingId}>
      <h2 id={headingId}>{t('Work history')}</h2>
      {roles.length === 0 && <p>{t('No roles added yet.')}</p>}
      {roles.map((role, index) => (
        <details
          className="profile-record"
          key={role.id}
          onInvalid={(event) => {
            // Reveal the invalid field before the browser tries to focus it.
            event.currentTarget.open = true;
          }}
        >
          <summary>
            {[role.title.trim() || t('Role {number}', { number: index + 1 }), role.company.trim()]
              .filter(Boolean)
              .join(' · ')}
          </summary>
          <div className="profile-record-fields">
            <label>
              {t('Role title')}
              <input
                value={role.title}
                required
                maxLength={100}
                onChange={(event) => edit(role.id, { title: event.target.value })}
              />
            </label>
            <label>
              {t('Company')}
              <input
                value={role.company}
                maxLength={160}
                onChange={(event) => edit(role.id, { company: event.target.value })}
              />
            </label>
            <label>
              {t('Location')}
              <input
                value={role.location ?? ''}
                maxLength={200}
                onChange={(event) => edit(role.id, { location: event.target.value })}
              />
            </label>
            <label>
              {t('Dates')}
              <input
                value={role.period}
                maxLength={100}
                placeholder={t('e.g. Jan 2022 – present')}
                onChange={(event) => edit(role.id, { period: event.target.value })}
              />
            </label>
          </div>
          <label>
            {t('Responsibilities')}
            <textarea
              value={role.responsibilities.join('\n')}
              rows={3}
              onChange={(event) =>
                edit(role.id, { responsibilities: event.target.value.split('\n') })
              }
            />
          </label>
          <ResumeQuotes quotes={sourceQuotes?.[role.id]} />
          <button
            type="button"
            className="quiet"
            aria-label={t('Remove role {name}', { name: role.title || index + 1 })}
            onClick={() => onChange(roles.filter((row) => row.id !== role.id))}
          >
            {t('Remove role')}
          </button>
        </details>
      ))}
      <button
        type="button"
        className="quiet"
        onClick={() =>
          onChange([
            ...roles,
            {
              id: crypto.randomUUID(),
              title: '',
              company: '',
              location: '',
              period: '',
              responsibilities: [],
            },
          ])
        }
      >
        {t('Add role')}
      </button>
    </section>
  );
}

export function ProfileCredentials({
  type,
  records,
  onChange,
}: {
  type: 'education' | 'certifications';
  records: Credential[];
  onChange: (records: Credential[]) => void;
}) {
  const t = useT(settingsMessages);
  const headingId = useId();
  const education = type === 'education';
  const nameLabel = t(education ? 'Degree or program' : 'Certification');
  const organizationLabel = t(education ? 'School' : 'Issuer');
  function edit(id: string, change: Partial<Credential>) {
    onChange(records.map((row) => (row.id === id ? { ...row, ...change } : row)));
  }
  return (
    <section className="profile-records" aria-labelledby={headingId}>
      <h2 id={headingId}>{t(education ? 'Education' : 'Certifications')}</h2>
      {records.map((record, index) => (
        <fieldset className="profile-record" key={record.id}>
          <legend>{record.name || `${nameLabel} ${index + 1}`}</legend>
          <div className="profile-record-fields">
            <label>
              {nameLabel}
              <input
                value={record.name}
                required
                maxLength={200}
                onChange={(event) => edit(record.id, { name: event.target.value })}
              />
            </label>
            <label>
              {organizationLabel}
              <input
                value={record.organization}
                maxLength={160}
                onChange={(event) => edit(record.id, { organization: event.target.value })}
              />
            </label>
            <label>
              {t('Dates')}
              <input
                value={record.period}
                maxLength={100}
                onChange={(event) => edit(record.id, { period: event.target.value })}
              />
            </label>
          </div>
          <button
            type="button"
            className="quiet"
            aria-label={t('Remove {name}', { name: record.name || `${nameLabel} ${index + 1}` })}
            onClick={() => onChange(records.filter((row) => row.id !== record.id))}
          >
            {t('Remove')}
          </button>
        </fieldset>
      ))}
      <button
        type="button"
        className="quiet"
        onClick={() =>
          onChange([
            ...records,
            { id: crypto.randomUUID(), name: '', organization: '', period: '' },
          ])
        }
      >
        {t(education ? 'Add education' : 'Add certification')}
      </button>
    </section>
  );
}

export function workHistoryForSave(roles: WorkRole[] | null | undefined) {
  return roles?.map((role) => ({
    ...role,
    responsibilities: role.responsibilities.map((value) => value.trim()).filter(Boolean),
  }));
}
