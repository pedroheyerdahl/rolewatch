'use client';
import { useEffect, useState } from 'react';
import type { FormEvent, KeyboardEvent } from 'react';
import type { Criteria } from './types';

function Tags({ label, help, values, onChange }: {
  label: string; help: string; values: string[]; onChange: (values: string[]) => void;
}) {
  const [draft, setDraft] = useState('');
  const add = () => {
    const value = draft.trim();
    if (value && !values.some(item => item.toLowerCase() === value.toLowerCase())) onChange([...values, value]);
    setDraft('');
  };
  return <div className="brief-tag-field">
    <h3>{label}</h3><p>{help}</p>
    <div className="brief-chips">{values.map((value, i) => <span className="brief-chip" key={value}>
      {value}<button type="button" aria-label={`Remove ${value} from ${label}`} onClick={() => onChange(values.filter((_, j) => j !== i))}>×</button>
    </span>)}</div>
    <div className="brief-add">
      <input aria-label={`Add ${label}`} value={draft} onChange={event => setDraft(event.target.value)}
        onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => { if (event.key === 'Enter') { event.preventDefault(); add(); } }} />
      <button type="button" onClick={add}>Add</button>
    </div>
  </div>;
}

export function CriteriaEditor({ criteria, busy, onSave, onChange }: {
  criteria: Criteria | null; busy: boolean; onSave: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  onChange: (criteria: Criteria) => void;
}) {
  const [countryNames, setCountryNames] = useState<Record<string, string>>({});
  const [countryError, setCountryError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setCountryError(false);
    fetch('/api/countries')
      .then(response => { if (!response.ok) throw new Error('Countries unavailable'); return response.json(); })
      .then(data => { if (!Object.keys(data).length) throw new Error('Countries unavailable'); if (active) setCountryNames(data); })
      .catch(() => { if (active) setCountryError(true); });
    return () => { active = false; };
  }, [attempt]);

  const countryOptions = Object.entries(countryNames).sort((a, b) => a[1].localeCompare(b[1]));
  if (countryError) return <section className="page-section">
    <p role="alert">Could not load countries.</p><button type="button" onClick={() => setAttempt(value => value + 1)}>Retry</button>
  </section>;
  if (!criteria || !countryOptions.length) return <section className="page-section"><p>Loading search brief…</p></section>;

  const authorized = [...new Set(criteria.authorized)];
  const period = criteria.pay_period;
  const divisor = period === 'monthly' ? 12 : 1;
  return <section className="page-section criteria-page">
    <p className="section-intro">Set where you can work, your compensation and the work you want.</p>
    <form className="criteria-form" onSubmit={event => void onSave(event)}>
      <section className="criteria-group">
        <h2>Where you can work</h2>
        <div className="brief-countries">
          <label>Country of residence
            <select value={criteria.residence} onChange={event => onChange({ ...criteria, residence: event.target.value })}>
              {countryOptions.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
            </select>
          </label>
          <label>Additional work authorization
            <select value="" onChange={event => {
              if (event.target.value) onChange({ ...criteria, authorized: [...authorized, event.target.value] });
            }}>
              <option value="">Add an authorized country</option>
              {countryOptions.filter(([code]) => code !== criteria.residence && !authorized.includes(code))
                .map(([code, name]) => <option key={code} value={code}>{name}</option>)}
            </select>
          </label>
        </div>
        <div className="brief-chips">{authorized.map(code => <span className="brief-chip" key={code}>
          {countryNames[code] || code}<button type="button" aria-label={`Remove ${code} authorization`}
            onClick={() => onChange({ ...criteria, authorized: authorized.filter(item => item !== code) })}>×</button>
        </span>)}</div>
        <p className="field-help">Authorization alone does not establish remote eligibility.</p>
        <label>Employer headquarters <span>Separate from where you work or have authorization.</span>
          <select value={criteria.employer_preference} onChange={event => onChange({ ...criteria, employer_preference: event.target.value as Criteria['employer_preference'] })}>
            <option value="any">Any country</option><option value="abroad">Prefer employers abroad</option>
            <option value="exclude-local">Require an employer based abroad</option>
          </select>
        </label>
        <p className="field-help">Requiring an employer abroad also requires evidence that you can work from your country. Listings with missing evidence go to Screened out.</p>
      </section>
      <section className="criteria-group">
        <h2>Compensation</h2><p>Set a minimum and an aspirational target in USD.</p>
        <div className="criteria-pay">
          <label>Pay period
            <select value={period} onChange={event => onChange({ ...criteria, pay_period: event.target.value as Criteria['pay_period'] })}>
              <option value="annual">Per year</option><option value="monthly">Per month</option>
            </select>
          </label>
          <label>Minimum · USD<input type="number" min="1" step="any" required value={criteria.salary_minimum / divisor}
            onChange={event => onChange({ ...criteria, salary_minimum: Math.round(Number(event.target.value) * divisor) })} /></label>
          <label>Target · USD<input type="number" min={criteria.salary_minimum / divisor} step="any" required value={criteria.salary_target / divisor}
            onChange={event => onChange({ ...criteria, salary_target: Math.round(Number(event.target.value) * divisor) })} /></label>
        </div>
        <p className="field-help">A comparable published maximum below your minimum is screened out. Undisclosed or incomparable pay stays visible.</p>
      </section>
      <section className="criteria-group">
        <h2>Work you’re looking for</h2><p>Titles guide discovery. The primary responsibility must match a work target.</p>
        <div className="brief-tag-grid">{([
          ['titles', 'Role titles', 'Titles to search for'],
          ['skills', 'Work targets', 'Responsibilities the role must own'],
          ['avoid', 'Work to avoid', 'Exclude when it is the main focus'],
        ] as const).map(([field, label, help]) => <Tags key={field} label={label} help={help} values={criteria[field]}
          onChange={values => onChange({ ...criteria, [field]: values })} />)}</div>
      </section>
      <button disabled={busy} type="submit">Save search brief</button>
    </form>
  </section>;
}
