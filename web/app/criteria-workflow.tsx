'use client';
import type { Criteria } from './types';
import type { FormEvent } from 'react';

export function CriteriaEditor({ criteria, busy, onSave, onChange }: {
  criteria: Criteria | null; busy: boolean; onSave: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  onChange: (criteria: Criteria) => void;
}) {
  if (!criteria) return <section className="page-section"><p>Loading search criteria…</p></section>;
  const terms = (field: 'titles' | 'skills' | 'avoid', label: string, hint: string, rows: number) =>
    <label>{label} <span>{hint}</span>
      <textarea rows={rows} value={criteria[field].join('\n')} onChange={(event) => onChange({ ...criteria, [field]: event.target.value.split('\n') })} />
    </label>;
  return <section className="page-section criteria-page">
    <p className="eyebrow">SEARCH SETUP</p><h1>Search criteria</h1>
    <p className="section-intro">Set the work you want to do and the constraints for each opening.</p>
    <form className="criteria-form" onSubmit={(event) => void onSave(event)}>
      <section className="criteria-group" aria-labelledby="roles-heading">
        <h2 id="roles-heading">Roles and work</h2>
        {terms('titles', 'Desired role titles', 'One title per line. Sets the level and guides discovery.', 5)}
        {terms('skills', 'Work you want', 'One skill or responsibility per line. A job matches when this is its main deliverable.', 8)}
        {terms('avoid', 'Work to rule out', 'One kind of work per line. A job is excluded when this is its main deliverable.', 4)}
      </section>
      <section className="criteria-group" aria-labelledby="location-heading">
        <h2 id="location-heading">Location and compensation</h2>
        <div className="location-policy">
          <h3>Remote work from Brazil</h3>
          <p>Brazil, Latin America (LATAM) when Brazil is eligible, and worldwide remote (global or anywhere) all qualify. Unclear eligibility goes to review.</p>
        </div>
        <div className="criteria-pay">
          <label>Annual salary reference ($/year)<input type="number" min="1" max="10000000" required value={criteria.salary_reference} onChange={(event) => onChange({ ...criteria, salary_reference: Number(event.target.value) })} /></label>
          <label>Preferred annual salary ($/year)<input type="number" min="1" max="10000000" required value={criteria.salary_preferred} onChange={(event) => onChange({ ...criteria, salary_preferred: Number(event.target.value) })} /></label>
        </div>
        <p className="field-help">The reference is a guide for evaluating offers. Undisclosed pay stays visible.</p>
      </section>
      <button disabled={busy} type="submit">Save search criteria</button>
    </form>
  </section>;
}
