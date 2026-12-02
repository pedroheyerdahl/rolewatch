'use client';
import { useEffect, useState } from 'react';
import type { FormEvent, KeyboardEvent } from 'react';
import type { Criteria } from './types';
import { api, send } from './api-client';
import { PayRange } from './pay-range';

const employmentTypes = [
  ['full-time', 'Full-time'], ['part-time', 'Part-time'], ['contract', 'Contract'],
  ['temporary', 'Temporary'], ['internship', 'Internship'], ['volunteer', 'Volunteer'], ['other', 'Other'],
] as const;

const languageCodes = ['af', 'ar', 'bg', 'bn', 'ca', 'cs', 'cy', 'da', 'de', 'el', 'en', 'es', 'et', 'fa',
  'fi', 'fr', 'gu', 'he', 'hi', 'hr', 'hu', 'id', 'it', 'ja', 'kn', 'ko', 'lt', 'lv', 'mk', 'ml', 'mr',
  'ne', 'nl', 'no', 'pa', 'pl', 'pt', 'ro', 'ru', 'sk', 'sl', 'so', 'sq', 'sv', 'sw', 'ta', 'te', 'th',
  'tl', 'tr', 'uk', 'ur', 'vi', 'zh-cn', 'zh-tw'];
const languageNames = new Intl.DisplayNames(['en'], { type: 'language' });
type LocationCatalog = Record<'countries' | 'regions' | 'subregions' | 'legacy_regions', Record<string, string>>;
const terms = (values: string[]) => values.map((value) => value.trim()).filter(Boolean);

function Tags({ label, help, values, disabled, onChange }: {
  label: string; help: string; values: string[]; disabled: boolean; onChange: (values: string[]) => void;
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
      {value}<button type="button" disabled={disabled} aria-label={`Remove ${value} from ${label}`} onClick={() => onChange(values.filter((_, j) => j !== i))}>×</button>
    </span>)}</div>
    <div className="brief-add">
      <input aria-label={`Add ${label}`} disabled={disabled} value={draft} onChange={event => setDraft(event.target.value)}
        onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => { if (event.key === 'Enter') { event.preventDefault(); add(); } }} />
      <button type="button" disabled={disabled} onClick={add}>Add</button>
    </div>
  </div>;
}

export function CriteriaEditor({ continueOnSave, scrollToCompanies }: {
  continueOnSave?: boolean;
  scrollToCompanies?: boolean;
}) {
  const [criteria, setCriteria] = useState<Criteria | null>(null);
  const [locationCatalog, setLocationCatalog] = useState<LocationCatalog | null>(null);
  const [loadError, setLoadError] = useState('');
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [saveFeedback, setSaveFeedback] = useState<{ text: string; error?: boolean } | null>(null);
  const [addingCountry, setAddingCountry] = useState(false);
  const [loadingSuggestions, setLoadingSuggestions] = useState(false);
  const [suggestionStatus, setSuggestionStatus] = useState('');
  const [suggestionPrompt, setSuggestionPrompt] = useState('');
  const [locationSearch, setLocationSearch] = useState('');
  useEffect(() => {
    let active = true;
    setLoadError('');
    const countries = api<LocationCatalog>('countries?include_regions=true').then(data => {
      if (!data.countries || !Object.keys(data.countries).length) throw new Error('Countries unavailable');
      return data;
    }).catch(() => { throw new Error('Could not load countries.'); });
    void Promise.all([api<Criteria>('criteria'), countries])
      .then(([nextCriteria, nextCatalog]) => {
        if (!active) return;
        setCriteria(nextCriteria);
        setLocationCatalog(nextCatalog);
      }).catch(reason => {
        if (active) setLoadError(reason instanceof Error ? reason.message : 'Could not load search preferences.');
      });
    return () => { active = false; };
  }, [loadAttempt]);

  const ready = criteria !== null && locationCatalog !== null;
  useEffect(() => {
    if (scrollToCompanies && ready) document.getElementById('companies')?.scrollIntoView();
  }, [scrollToCompanies, ready]);

  if (loadError) return <section className="page-section">
    <p role="alert">{loadError}</p><button type="button" onClick={() => setLoadAttempt(value => value + 1)}>Retry</button>
  </section>;
  if (!criteria || !locationCatalog) return <section className="page-section"><p role="status">Loading search preferences…</p></section>;

  function onChange(next: Criteria) {
    setCriteria(next);
    setSaveFeedback(null);
  }
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!criteria || busy || loadingSuggestions) return;
    const submittedFrom = window.location.search;
    setBusy(true);
    setSaveFeedback(null);
    try {
      const saved = await send<Criteria>('criteria', 'PUT', {
        ...criteria, titles: terms(criteria.titles), skills: terms(criteria.skills), avoid: terms(criteria.avoid),
      });
      setCriteria(saved);
      setSaveFeedback({ text: 'Search preferences saved.' });
      if (continueOnSave && window.location.search === submittedFrom) window.history.pushState(null, '', '/');
    } catch (reason) {
      setSaveFeedback({ text: reason instanceof Error ? reason.message : 'Could not save search preferences.', error: true });
    } finally {
      setBusy(false);
    }
  }

  const { countries: countryNames, regions, subregions, legacy_regions: legacyRegions } = locationCatalog;
  const countryOptions = Object.entries(countryNames).sort((a, b) => a[1].localeCompare(b[1]));
  const authorized = [...new Set(criteria.authorized)];
  const availableCountries = countryOptions.filter(([code]) => code !== criteria.residence && !authorized.includes(code));
  const locations = criteria.employer_locations || [];
  const locationNames = { ...countryNames, ...regions, ...subregions, ...legacyRegions };
  const locationGroups = [
    ['Regions', Object.entries(regions)],
    ['Subregions', Object.entries(subregions)],
    ['Countries', countryOptions],
    ['Previously selected', Object.entries(legacyRegions).filter(([code]) => locations.includes(code))],
  ] as const;
  const locationMatches = ([code, name]: [string, string]) =>
    `${name} ${code}`.toLowerCase().includes(locationSearch.trim().toLowerCase());
  const selectedLanguages = criteria.excluded_posting_languages || [];
  const languageOptions = languageCodes.map(code => [code, languageNames.of(code) || code] as const)
    .sort((a, b) => a[1].localeCompare(b[1]));
  async function suggestTargets() {
    setLoadingSuggestions(true);
    setSuggestionStatus('');
    try {
      const { work, titles } = await send<{ work: string[]; titles: string[] }>('profile/work-suggestions', 'POST', { prompt: suggestionPrompt });
      setCriteria(current => current && { ...current, titles, skills: work });
      setSaveFeedback(null);
      setSuggestionStatus('Review and edit these suggestions, then save your search preferences.');
    } catch (reason) {
      setSuggestionStatus(reason instanceof Error ? reason.message : 'Could not generate suggestions.');
    } finally {
      setLoadingSuggestions(false);
    }
  }

  return <section className="page-section criteria-page">
    <form className="criteria-form" onSubmit={event => void save(event)}>
      <section className="criteria-group">
        <h3>Search targets</h3>
        <p>Ask AI to suggest role titles and responsibilities from your profile. Review the draft before saving.</p>
        <label>What kind of work would you like? (optional)
          <textarea maxLength={2000} disabled={loadingSuggestions} value={suggestionPrompt}
            onChange={event => setSuggestionPrompt(event.target.value)} />
        </label>
        <button type="button" className="quiet" disabled={busy || loadingSuggestions}
          onClick={() => void suggestTargets()}>{loadingSuggestions ? 'Generating…' : 'Suggest search targets'}</button>
        {suggestionStatus && <p role="status">{suggestionStatus}</p>}
        <div className="brief-tag-grid">{([
          ['titles', 'Role titles', 'Titles to search for'],
          ['skills', 'Target responsibilities', 'Work you want to do in your next role'],
          ['avoid', 'Work to avoid', 'Exclude when it is the main focus'],
        ] as const).map(([field, label, help]) => <Tags key={field} label={label} help={help} values={criteria[field]}
          disabled={loadingSuggestions && field !== 'avoid'}
          onChange={values => onChange({ ...criteria, [field]: values })} />)}</div>
      </section>
      <section className="criteria-group">
        <h3>Where you can work</h3>
        <div className="brief-countries">
          <label>Country of residence
            <select value={criteria.residence} onChange={event => onChange({ ...criteria, residence: event.target.value })}>
              {countryOptions.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
            </select>
          </label>
        </div>
        <h3>Other countries where you’re authorized to work</h3>
        {addingCountry ? <div className="brief-add">
          <select aria-label="Choose an authorized country" autoFocus value="" onChange={event => {
            if (!event.target.value) return;
            onChange({ ...criteria, authorized: [...authorized, event.target.value] });
            setAddingCountry(false);
          }}>
            <option value="">Choose a country</option>
            {availableCountries.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
          </select>
          <button type="button" className="quiet" onClick={() => setAddingCountry(false)}>Cancel</button>
        </div> : <button type="button" className="quiet" disabled={!availableCountries.length}
          onClick={() => setAddingCountry(true)}>Add country</button>}
        <div className="brief-chips">{authorized.map(code => <span className="brief-chip" key={code}>
          {countryNames[code] || code}<button type="button" aria-label={`Remove ${code} authorization`}
            onClick={() => onChange({ ...criteria, authorized: authorized.filter(item => item !== code) })}>×</button>
        </span>)}</div>
        <p className="field-help">Authorization alone does not establish remote eligibility. Unclear locations stay visible for review.</p>
      </section>
      <section className="criteria-group" aria-labelledby="employer-location-heading">
        <h3 id="employer-location-heading">Employer headquarters</h3>
        <p>Choose where employers are based. This is separate from where you can work.</p>
        <details className="location-picker">
          <summary>{locations.length ? locations.map(code => locationNames[code] || code).join(', ') : 'Anywhere'}</summary>
          <div className="location-picker-options">
            <label>Search countries or regions
              <input type="search" value={locationSearch} onChange={event => setLocationSearch(event.target.value)} />
            </label>
            <button type="button" className="quiet" onClick={() => onChange({ ...criteria, employer_location_mode: 'any', employer_locations: [] })}>Anywhere</button>
            <div className="location-picker-list">{locationGroups.map(([label, options]) => {
              const matches = options.filter(locationMatches);
              return matches.length ? <fieldset key={label}><legend>{label}</legend>{matches.map(([code, name]) =>
                <label className="check-option" key={code}><input type="checkbox" checked={locations.includes(code)} onChange={event => {
                  const selected = event.target.checked ? [...locations, code] : locations.filter(item => item !== code);
                  onChange({ ...criteria, employer_locations: selected,
                    employer_location_mode: selected.length ? (criteria.employer_location_mode === 'any' ? 'include' : criteria.employer_location_mode) : 'any' });
                }} />{name}</label>)}</fieldset> : null;
            })}</div>
          </div>
        </details>
        {locations.length > 0 && <label>How to use these locations
          <select value={criteria.employer_location_mode} onChange={event => onChange({ ...criteria, employer_location_mode: event.target.value as Criteria['employer_location_mode'] })}>
            <option value="include">Only these locations</option>
            <option value="exclude">Exclude these locations</option>
            <option value="prefer-outside">Prefer employers outside these locations</option>
          </select>
        </label>}
        <p className="field-help">Jobs with unknown headquarters stay visible.</p>
      </section>
      <section className="criteria-group">
        <h3>Employment and job postings</h3>
        <fieldset className="criteria-checkboxes"><legend>Employment types</legend>
          <p>Choose the types you want. Leave all unselected to include every type.</p>
          {employmentTypes.map(([value, label]) => <label className="check-option" key={value}>
            <input type="checkbox" checked={(criteria.employment_types || []).includes(value)} onChange={event => onChange({ ...criteria,
              employment_types: event.target.checked ? [...(criteria.employment_types || []), value]
                : (criteria.employment_types || []).filter(item => item !== value) })} />{label}
          </label>)}
        </fieldset>
        <label>Exclude job postings written in
          <select value="" onChange={event => {
            if (event.target.value) onChange({ ...criteria, excluded_posting_languages: [...selectedLanguages, event.target.value] });
          }}>
            <option value="">Add a language</option>
            {languageOptions.filter(([code]) => !selectedLanguages.includes(code)).map(([code, name]) => <option key={code} value={code}>{name}</option>)}
          </select>
        </label>
        <div className="brief-chips">{selectedLanguages.map(code => <span className="brief-chip" key={code}>
          {languageNames.of(code) || code}<button type="button" aria-label={`Remove ${languageNames.of(code) || code} language exclusion`}
            onClick={() => onChange({ ...criteria, excluded_posting_languages: selectedLanguages.filter(item => item !== code) })}>×</button>
        </span>)}</div>
        <label className="check-option"><input type="checkbox" checked={!!criteria.exclude_local_payroll}
          onChange={event => onChange({ ...criteria, exclude_local_payroll: event.target.checked })} />
          Hide jobs requiring local payroll in my country</label>
        {criteria.exclude_local_payroll && <p className="field-help">Requires model screening and an explicit hiring requirement in the posting.</p>}
      </section>
      <PayRange criteria={criteria} onChange={onChange} />
      <button disabled={busy || loadingSuggestions} type="submit">{continueOnSave ? 'Save and continue' : 'Save search preferences'}</button>
      {saveFeedback && <p className={saveFeedback.error ? 'error' : 'notice'} role={saveFeedback.error ? 'alert' : 'status'}>{saveFeedback.text}</p>}
    </form>
  </section>;
}
