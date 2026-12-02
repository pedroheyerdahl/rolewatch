'use client';
import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { FormEvent, KeyboardEvent } from 'react';
import type { Criteria } from './types';
import { api, apiQuery, send } from './api-client';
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
const countryAliases = new Map([['uk', 'united kingdom'], ['us', 'united states'], ['usa', 'united states']]);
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

export function CriteriaEditor({ active, continueOnSave, scrollToCompanies }: {
  active: boolean;
  continueOnSave?: boolean;
  scrollToCompanies?: boolean;
}) {
  const queryClient = useQueryClient();
  const criteriaQuery = useQuery({
    ...apiQuery<Criteria>('criteria'),
    enabled: active,
    subscribed: active,
  });
  const countries = useQuery({
    queryKey: ['countries', 'regions'],
    queryFn: async ({ signal }) => {
      const data = await api<LocationCatalog>('countries?include_regions=true', { signal });
      if (!data.countries || !Object.keys(data.countries).length) throw new Error('Countries unavailable');
      return data;
    },
    enabled: active,
    subscribed: active,
  });
  const [draft, setDraft] = useState<Criteria | null>(null);
  const criteria = draft ?? criteriaQuery.data;
  const locationCatalog = countries.data;
  const [addingCountry, setAddingCountry] = useState(false);
  const [suggestionPrompt, setSuggestionPrompt] = useState('');
  const [choosingLocations, setChoosingLocations] = useState(false);
  const [locationSearch, setLocationSearch] = useState('');
  const locationTrigger = useRef<HTMLButtonElement>(null);

  const save = useMutation({
    mutationFn: ({ criteria }: { criteria: Criteria; returnAfterSave: boolean; submittedFrom: string }) => send<Criteria>('criteria', 'PUT', {
      ...criteria, titles: terms(criteria.titles), skills: terms(criteria.skills), avoid: terms(criteria.avoid),
    }),
    onSuccess: async (saved, { returnAfterSave, submittedFrom }) => {
      await queryClient.cancelQueries({ queryKey: ['criteria'] });
      queryClient.setQueryData(['criteria'], saved);
      setDraft(null);
      await Promise.all(['jobs', 'runs', 'run-latest'].map(key => queryClient.invalidateQueries({ queryKey: [key] })));
      if (returnAfterSave && window.location.search === submittedFrom) window.history.pushState(null, '', '/');
    },
  });
  const suggestions = useMutation({
    mutationFn: () => send<{ work: string[]; titles: string[] }>('profile/work-suggestions', 'POST', { prompt: suggestionPrompt }),
    onSuccess: ({ work, titles }) => {
      setDraft(previous => {
        const current = previous ?? queryClient.getQueryData<Criteria>(['criteria']);
        return current ? { ...current, titles, skills: work } : previous;
      });
      save.reset();
    },
  });
  const busy = save.isPending;
  const loadingSuggestions = suggestions.isPending;
  const suggestionStatus = suggestions.error?.message
    ?? (suggestions.isSuccess ? 'Review and edit these suggestions, then save your search preferences.' : '');
  const ready = !!criteria && !!locationCatalog;

  useEffect(() => {
    if (active && scrollToCompanies && ready) document.getElementById('companies')?.scrollIntoView();
  }, [active, scrollToCompanies, ready]);

  const loadError = criteriaQuery.error?.message ?? (countries.isError ? 'Could not load countries.' : '');
  if (loadError) return <section className="page-section">
    <p role="alert">{loadError}</p><button type="button" onClick={() => {
      if (criteriaQuery.isError) void criteriaQuery.refetch();
      if (countries.isError) void countries.refetch();
    }}>Retry</button>
  </section>;
  if (!criteria || !locationCatalog) return <section className="page-section"><p role="status">Loading search preferences…</p></section>;

  function onChange(next: Criteria) {
    setDraft(next);
    if (!busy) save.reset();
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (criteria && !busy && !loadingSuggestions) {
      save.mutate({ criteria, returnAfterSave: !!continueOnSave, submittedFrom: window.location.search });
    }
  }

  const { countries: countryNames, regions, subregions, legacy_regions: legacyRegions } = locationCatalog;
  const countryOptions = Object.entries(countryNames).sort((a, b) => a[1].localeCompare(b[1]));
  const authorized = [...new Set(criteria.authorized)];
  const availableCountries = countryOptions.filter(([code]) => code !== criteria.residence && !authorized.includes(code));
  const locationNames = { ...countryNames, ...regions, ...subregions, ...legacyRegions };
  const query = locationSearch.trim().toLowerCase();
  const locationNameQuery = countryAliases.get(query) ?? query;
  const locations = criteria.employer_locations;
  const locationGroups = [
    ['Regions', Object.entries(regions)],
    ['Subregions', query ? Object.entries(subregions) : []],
    ['Countries', query ? countryOptions : []],
    ['Previously selected', Object.entries(legacyRegions).filter(([code]) => locations.includes(code))],
  ] as const;
  const locationResults = locationGroups.map(([label, options]) => [label, options.filter(([code, name]) =>
    code.toLowerCase() === query || name.toLowerCase().includes(locationNameQuery))] as const).filter(([, options]) => options.length);
  const selectedLanguages = criteria.excluded_posting_languages || [];
  const languageOptions = languageCodes.map(code => [code, languageNames.of(code) || code] as const)
    .sort((a, b) => a[1].localeCompare(b[1]));
  return <section className="page-section criteria-page">
    <form className="criteria-form" onSubmit={submit}>
      <section className="criteria-group">
        <h3>Search targets</h3>
        <p>Ask AI to suggest role titles and responsibilities from your profile. Review the draft before saving.</p>
        <label>What kind of work would you like? (optional)
          <textarea maxLength={2000} disabled={loadingSuggestions} value={suggestionPrompt}
            onChange={event => setSuggestionPrompt(event.target.value)} />
        </label>
        <button type="button" className="quiet" disabled={busy || loadingSuggestions}
          onClick={() => suggestions.mutate()}>{loadingSuggestions ? 'Generating…' : 'Suggest search targets'}</button>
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
        <p>Choose headquarters locations to include. Jobs with unknown headquarters stay visible.</p>
        <div className="location-selection">
          <div className="brief-chips">{locations.length ? locations.map(code =>
            <span className="brief-chip" key={code}>{locationNames[code]}
              <button type="button" aria-label={`Remove ${locationNames[code]}`} onClick={() => {
                onChange({ ...criteria, employer_locations: locations.filter(item => item !== code) });
                locationTrigger.current?.focus();
              }}>×</button>
            </span>) : 'Any headquarters'}</div>
          <button type="button" className="quiet" ref={locationTrigger} aria-expanded={choosingLocations}
            aria-controls={choosingLocations ? 'headquarters-picker' : undefined}
            onClick={() => {
              setLocationSearch('');
              setChoosingLocations(!choosingLocations);
            }}>{choosingLocations ? 'Done' : 'Choose locations'}</button>
        </div>
        {choosingLocations && <div className="location-picker" id="headquarters-picker" onKeyDown={event => {
          if (event.key === 'Escape') {
            event.preventDefault();
            setChoosingLocations(false);
            locationTrigger.current?.focus();
          }
        }}>
          <label>Search countries or regions
            <input type="search" autoFocus value={locationSearch} onChange={event => setLocationSearch(event.target.value)}
              onKeyDown={event => { if (event.key === 'Enter') event.preventDefault(); }} />
          </label>
          <div className="location-picker-list">{locationResults.map(([group, options]) =>
            <fieldset key={group}><legend>{group}</legend>{options.map(([code, name]) =>
              <label className="check-option" key={code}><input type="checkbox" checked={locations.includes(code)}
                onChange={event => onChange({ ...criteria, employer_locations: event.target.checked
                  ? [...locations, code] : locations.filter(item => item !== code) })} />{name}</label>)}</fieldset>)}
            {!locationResults.length && <p className="field-help">No matching countries or regions.</p>}
          </div>
        </div>}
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
      {save.error && <p className="error" role="alert">{save.error.message}</p>}
      {save.isSuccess && <p className="notice" role="status">Search preferences saved.</p>}
    </form>
  </section>;
}
