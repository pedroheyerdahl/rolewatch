'use client';
import { useLocale, useT } from './locale-provider';
import { translate } from '../lib/locale';
import { settingsMessages } from '../lib/settings-messages';
import { useRouter } from 'next/navigation';
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { FormEvent } from 'react';
import { ROLE_LEVEL_LABELS, type RoleLevel, type SearchPreferencesData } from '../lib/types';
import { apiQuery, send } from '../lib/api-client';
import { CompanySettings } from './company-settings';
import { PayPreferences } from './pay-preferences';
import { Popup } from './popup';
import { WorkspaceSelect } from './workspace-select';
import { WorkspaceIcon } from './workspace-icon';
import { Chip, TagInput, toggleValue } from './input-controls';
import { ApiErrorText, RetryAlert, SavedNotice } from './workflow-feedback';

const employmentTypes = [
  ['full-time', 'Full-time'],
  ['part-time', 'Part-time'],
  ['contract', 'Contract'],
  ['temporary', 'Temporary'],
  ['internship', 'Internship'],
  ['volunteer', 'Volunteer'],
  ['other', 'Other'],
] as const;

const workArrangements = [
  ['remote', 'Remote'],
  ['hybrid', 'Hybrid'],
  ['onsite', 'On-site'],
] as const;

const languageCodes = [
  'af',
  'ar',
  'bg',
  'bn',
  'ca',
  'cs',
  'cy',
  'da',
  'de',
  'el',
  'en',
  'es',
  'et',
  'fa',
  'fi',
  'fr',
  'gu',
  'he',
  'hi',
  'hr',
  'hu',
  'id',
  'it',
  'ja',
  'kn',
  'ko',
  'lt',
  'lv',
  'mk',
  'ml',
  'mr',
  'ne',
  'nl',
  'no',
  'pa',
  'pl',
  'pt',
  'ro',
  'ru',
  'sk',
  'sl',
  'so',
  'sq',
  'sv',
  'sw',
  'ta',
  'te',
  'th',
  'tl',
  'tr',
  'uk',
  'ur',
  'vi',
  'zh-cn',
  'zh-tw',
];
type LocationCatalog = Record<'countries' | 'regions' | 'subregions', Record<string, string>>;
const countryAliases = new Map([
  ['uk', 'united kingdom'],
  ['us', 'united states'],
  ['usa', 'united states'],
]);
const terms = (values: string[]) => values.map((value) => value.trim()).filter(Boolean);

function Tags({
  label,
  help,
  values,
  disabled,
  onChange,
}: {
  label: string;
  help: string;
  values: string[];
  disabled: boolean;
  onChange: (values: string[]) => void;
}) {
  const t = useT(settingsMessages);
  return (
    <div className="preferences-tag-field" data-pending-action={disabled || undefined}>
      <h3>{label}</h3>
      <p>{help}</p>
      <div className="input-chips">
        {values.map((value, i) => (
          <Chip
            key={value}
            label={value}
            disabled={disabled}
            removeLabel={t('Remove {value} from {label}', { value, label })}
            onRemove={() => onChange(values.filter((_, j) => j !== i))}
          />
        ))}
      </div>
      <TagInput
        values={values}
        onChange={onChange}
        inputLabel={t('Add {label}', { label })}
        disabled={disabled}
      />
    </div>
  );
}

function mergePreferredEmployers(
  savedEmployers: string[],
  draft: { base: string[]; values: string[] } | null,
) {
  if (!draft) return savedEmployers;
  const base = new Set(draft.base.map((name) => name.toLowerCase()));
  const edited = new Set(draft.values.map((name) => name.toLowerCase()));
  const saved = new Set(savedEmployers.map((name) => name.toLowerCase()));
  return [
    ...savedEmployers.filter(
      (name) => !base.has(name.toLowerCase()) || edited.has(name.toLowerCase()),
    ),
    ...draft.values.filter(
      (name) => !base.has(name.toLowerCase()) && !saved.has(name.toLowerCase()),
    ),
  ];
}

export function SearchPreferences({
  active,
  guidedSetup,
}: {
  active: boolean;
  guidedSetup?: boolean;
}) {
  const t = useT(settingsMessages);
  const locale = useLocale();
  const router = useRouter();
  const queryClient = useQueryClient();
  const criteriaQuery = useQuery({
    ...apiQuery<SearchPreferencesData>('criteria'),
    enabled: active,
    subscribed: active,
  });
  const countries = useQuery({
    ...apiQuery<LocationCatalog>('countries'),
    enabled: active,
    subscribed: active,
  });
  const [draft, setDraft] = useState<SearchPreferencesData | null>(null);
  const [employerDraft, setEmployerDraft] = useState<{ base: string[]; values: string[] } | null>(
    null,
  );
  const savedEmployers = criteriaQuery.data?.preferred_employers ?? [];
  const preferredEmployers = mergePreferredEmployers(savedEmployers, employerDraft);
  const base = draft ?? criteriaQuery.data;
  const criteria = base && { ...base, preferred_employers: preferredEmployers };
  const locationCatalog = countries.data;
  const chooseCountry = t('Choose a country');
  const localizedLocations = useMemo(() => {
    if (!locationCatalog) return;
    const { countries, regions, subregions } = locationCatalog;
    const names = new Intl.DisplayNames(locale, { type: 'region' });
    const countryNames = Object.fromEntries(
      Object.entries(countries).map(([code, name]) => [
        code,
        /^[A-Z]{2}$/.test(code) ? names.of(code) || name : name,
      ]),
    );
    const countryOptions = Object.entries(countryNames).sort((a, b) =>
      a[1].localeCompare(b[1], locale),
    );
    const residenceOptions = [
      { value: '', label: chooseCountry },
      ...countryOptions.map(([value, label]) => ({ value, label })),
    ];
    const localizedEntries = (items: Record<string, string>) =>
      Object.entries(items).map(
        ([code, name]) => [code, translate(locale, settingsMessages, name)] as const,
      );
    const regionOptions = localizedEntries(regions);
    const subregionOptions = localizedEntries(subregions);
    const locationNames = {
      ...countryNames,
      ...Object.fromEntries([...regionOptions, ...subregionOptions]),
    };
    return {
      countryNames,
      countryOptions,
      residenceOptions,
      regionOptions,
      subregionOptions,
      locationNames,
    };
  }, [chooseCountry, locale, locationCatalog]);
  const { languageNames, languageOptions } = useMemo(() => {
    const languageNames = new Intl.DisplayNames(locale, { type: 'language' });
    const languageOptions = languageCodes
      .map((value) => ({ value, label: languageNames.of(value) || value }))
      .sort((a, b) => a.label.localeCompare(b.label, locale));
    return { languageNames, languageOptions };
  }, [locale]);
  const residence = criteria?.residence;
  const authorizedCountries = criteria?.authorized;
  const authorizationOptions = useMemo(
    () =>
      localizedLocations?.residenceOptions.filter(
        ({ value }) => !value || (value !== residence && !authorizedCountries?.includes(value)),
      ) ?? [],
    [authorizedCountries, localizedLocations, residence],
  );
  const languageExclusions = criteria?.excluded_posting_languages;
  const addLanguage = t('Add a language');
  const languageExclusionOptions = useMemo(
    () => [
      { value: '', label: addLanguage },
      ...languageOptions.filter(({ value }) => !languageExclusions?.includes(value)),
    ],
    [addLanguage, languageExclusions, languageOptions],
  );
  const [addingCountry, setAddingCountry] = useState(false);
  const [suggestionPrompt, setSuggestionPrompt] = useState('');
  const [locationSearch, setLocationSearch] = useState('');
  const [showTargetError, setShowTargetError] = useState(false);

  const save = useMutation({
    mutationFn: ({
      criteria,
    }: {
      criteria: SearchPreferencesData;
      returnAfterSave: boolean;
      submittedFrom: string;
    }) =>
      send<SearchPreferencesData>('criteria', 'PUT', {
        ...criteria,
        titles: terms(criteria.titles),
        skills: terms(criteria.skills),
        avoid: terms(criteria.avoid),
        avoid_required_duties: terms(criteria.avoid_required_duties ?? []),
      }),
    onSuccess: async (saved, { returnAfterSave, submittedFrom }) => {
      await queryClient.cancelQueries({ queryKey: ['criteria'] });
      queryClient.setQueryData(['criteria'], saved);
      setDraft(null);
      setEmployerDraft(null);
      for (const key of ['jobs', 'runs', 'run-latest']) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
      const { pathname, search } = window.location;
      if (returnAfterSave && pathname + search === submittedFrom) {
        router.push('/inbox');
        window.scrollTo(0, 0);
      }
    },
  });
  const suggestions = useMutation({
    mutationFn: () =>
      send<{ work: string[]; titles: string[] }>('profile/work-suggestions', 'POST', {
        prompt: guidedSetup ? '' : suggestionPrompt,
      }),
    onSuccess: ({ work, titles }) => {
      setDraft((previous) => {
        const current = previous ?? queryClient.getQueryData<SearchPreferencesData>(['criteria']);
        return current ? { ...current, titles, skills: work } : previous;
      });
      save.reset();
    },
  });
  const busy = save.isPending;
  const loadingSuggestions = suggestions.isPending;
  const suggestionStatus = suggestions.isSuccess ? t('Suggestions are ready to edit below.') : '';

  const loadError =
    criteriaQuery.error?.message ?? (countries.isError ? t('Could not load countries.') : '');
  if (loadError || !criteria || !locationCatalog || !localizedLocations)
    return (
      <section className="page-section">
        {loadError ? (
          <RetryAlert
            error={loadError}
            onRetry={() => {
              if (criteriaQuery.isError) void criteriaQuery.refetch();
              if (countries.isError) void countries.refetch();
            }}
          />
        ) : (
          <p role="status">{t('Loading search preferences…')}</p>
        )}
        {active && !guidedSetup && <CompanySettings />}
      </section>
    );

  function onChange(next: SearchPreferencesData) {
    setDraft(next);
    if (!busy) save.reset();
  }
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!busy && !loadingSuggestions) {
      if (guidedSetup && !terms(criteria.skills).length) {
        setShowTargetError(true);
        return;
      }
      setShowTargetError(false);
      save.mutate({
        criteria,
        returnAfterSave: !!guidedSetup,
        submittedFrom: window.location.pathname + window.location.search,
      });
    }
  };

  const { countries: originalCountries, regions, subregions } = locationCatalog;
  const {
    countryNames,
    countryOptions,
    residenceOptions,
    regionOptions,
    subregionOptions,
    locationNames,
  } = localizedLocations;
  const {
    authorized,
    employer_locations: locations,
    employment_types: selectedEmploymentTypes,
    excluded_posting_languages: selectedLanguages,
  } = criteria;
  const selectedArrangements = criteria.work_arrangements ?? [];
  const targetLevels = criteria.target_levels ?? [];
  const canAddCountry = authorizationOptions.length > 1;
  const query = locationSearch.trim().toLowerCase();
  const nameQuery = countryAliases.get(query) ?? query;
  const locationGroups = [
    ['Regions', regionOptions],
    ['Subregions', query ? subregionOptions : []],
    ['Countries', query ? countryOptions : []],
  ] as const;
  const locationResults = locationGroups
    .map(([label, options]) => ({
      label,
      matches: options.filter(
        ([code, name]) =>
          code !== 'ANTARCTICA' &&
          code !== 'AQ' &&
          (code.toLowerCase() === query ||
            name.toLowerCase().includes(nameQuery) ||
            ((originalCountries[code] ?? regions[code] ?? subregions[code])
              ?.toLowerCase()
              .includes(nameQuery) ??
              false)),
      ),
    }))
    .filter(({ matches }) => matches.length);
  return (
    <section className={guidedSetup ? 'page-section guided-preferences' : 'page-section'}>
      <form id="search-preferences-form" onSubmit={submit}>
        <fieldset className="form-controls" disabled={busy} data-pending-action={busy || undefined}>
          <section className="preferences-group">
            <h3>{t('Search targets')}</h3>
            <p>
              {guidedSetup
                ? t(
                    'Add your own targets or get suggestions. Rolewatch sends relevant parts of your saved profile to its AI service for suggestions.',
                  )
                : t(
                    'Enter your own targets below or ask AI for suggestions. Rolewatch sends relevant parts of your saved profile and any instructions you enter here to its AI service.',
                  )}
            </p>
            {!guidedSetup && (
              <label>
                {t('What kind of work would you like? (optional)')}
                <textarea
                  maxLength={2000}
                  disabled={loadingSuggestions}
                  value={suggestionPrompt}
                  onChange={(event) => setSuggestionPrompt(event.target.value)}
                />
              </label>
            )}
            <button
              type="button"
              className="quiet"
              disabled={busy || loadingSuggestions}
              aria-busy={loadingSuggestions || undefined}
              aria-describedby="suggestion-help"
              onClick={() => suggestions.mutate()}
            >
              {loadingSuggestions ? t('Generating…') : t('Suggest search targets')}
            </button>
            <p id="suggestion-help" className="field-help">
              {t(
                'Suggestions replace the titles and responsibilities in this form. You can edit them before saving.',
              )}
            </p>
            {suggestions.error && (
              <p className="error" role="alert">
                <ApiErrorText message={suggestions.error.message} />
              </p>
            )}
            {suggestionStatus && (
              <p className="notice" role="status">
                {suggestionStatus}
              </p>
            )}
            <div className="preferences-tag-grid">
              {(
                [
                  ['titles', 'Role titles', 'Use titles you’d expect to see in a job posting.'],
                  [
                    'skills',
                    'Target responsibilities',
                    'Add at least one kind of work you want to do, such as onboarding customers or coordinating projects.',
                  ],
                  [
                    'avoid',
                    'Work to avoid',
                    'Add duties you’d rule out if they were the main focus of a job.',
                  ],
                  [
                    'avoid_required_duties',
                    'Required duties to rule out',
                    'Add duties you would decline even as part of a role you want, such as on-call rotation.',
                  ],
                ] as const
              )
                .filter(([field]) => !guidedSetup || field === 'titles' || field === 'skills')
                .map(([field, label, help]) => (
                  <Tags
                    key={field}
                    label={t(label)}
                    help={t(help)}
                    values={criteria[field] ?? []}
                    disabled={loadingSuggestions && (field === 'titles' || field === 'skills')}
                    onChange={(values) => onChange({ ...criteria, [field]: values })}
                  />
                ))}
            </div>
            <fieldset className="preferences-checkboxes">
              <legend>{t('Seniority level')}</legend>
              <p>
                {t(
                  'Choose levels to prioritize. Jobs at other or unclear levels can still appear.',
                )}
              </p>
              {(Object.keys(ROLE_LEVEL_LABELS) as RoleLevel[]).map((level) => (
                <label className="check-option" key={level}>
                  <input
                    type="checkbox"
                    checked={targetLevels.includes(level)}
                    onChange={(event) =>
                      onChange({
                        ...criteria,
                        target_levels: toggleValue(targetLevels, level, event.target.checked),
                      })
                    }
                  />
                  {t(ROLE_LEVEL_LABELS[level])}
                </label>
              ))}
            </fieldset>
          </section>
          <section className="preferences-group">
            <h3>{t('Where you can work')}</h3>
            <div className="preferences-countries">
              <WorkspaceSelect
                label={t('Country of residence')}
                name="residence"
                required
                value={criteria.residence ?? ''}
                onChange={(value) => onChange({ ...criteria, residence: value || null })}
                options={residenceOptions}
              />
            </div>
            {!guidedSetup && (
              <>
                <h3>{t('Other countries where you’re authorized to work')}</h3>
                {addingCountry ? (
                  <div className="add-input">
                    <WorkspaceSelect
                      label={t('Choose an authorized country')}
                      hideLabel
                      autoFocus
                      value=""
                      onChange={(value) => {
                        if (!value) return;
                        onChange({ ...criteria, authorized: [...authorized, value] });
                        setAddingCountry(false);
                      }}
                      options={authorizationOptions}
                    />
                    <button type="button" className="quiet" onClick={() => setAddingCountry(false)}>
                      {t('Cancel')}
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="quiet"
                    disabled={!canAddCountry}
                    data-unavailable={!canAddCountry || undefined}
                    onClick={() => setAddingCountry(true)}
                  >
                    {t('Add country')}
                  </button>
                )}
                <div className="input-chips">
                  {authorized.map((code) => (
                    <Chip
                      key={code}
                      label={countryNames[code] || code}
                      removeLabel={t('Remove {name} authorization', {
                        name: countryNames[code] || code,
                      })}
                      onRemove={() =>
                        onChange({
                          ...criteria,
                          authorized: authorized.filter((item) => item !== code),
                        })
                      }
                    />
                  ))}
                </div>
              </>
            )}
            <p className="field-help">
              {t(
                'Rolewatch checks whether the role can be worked from your country of residence. Jobs with unclear location rules can still appear in your inbox.',
              )}
            </p>
          </section>
          <section className="preferences-group">
            <fieldset className="preferences-checkboxes">
              <legend>{t('Work arrangement')}</legend>
              <p>
                {t(
                  'Choose the arrangements you want. Leave all unchecked to include every arrangement. Jobs with unclear arrangements can still appear in your inbox.',
                )}
              </p>
              {workArrangements.map(([value, label]) => (
                <label className="check-option" key={value}>
                  <input
                    type="checkbox"
                    checked={selectedArrangements.includes(value)}
                    onChange={(event) =>
                      onChange({
                        ...criteria,
                        work_arrangements: toggleValue(
                          selectedArrangements,
                          value,
                          event.target.checked,
                        ),
                      })
                    }
                  />
                  {t(label)}
                </label>
              ))}
            </fieldset>
          </section>
          {!guidedSetup && (
            <section className="preferences-group" aria-labelledby="employer-location-heading">
              <h3 id="employer-location-heading">{t('Employer headquarters')}</h3>
              <p>
                {t(
                  'Use this filter to choose where the employer is based. Jobs with unconfirmed headquarters can still appear in your inbox.',
                )}
              </p>
              <Popup className="location-picker">
                <summary>
                  {locations.length
                    ? locations.map((code) => locationNames[code]).join(', ')
                    : t('Any headquarters')}
                  <WorkspaceIcon name="chevronDown" />
                </summary>
                <div className="location-picker-options">
                  <label>
                    {t('Search countries or regions')}
                    <input
                      type="search"
                      value={locationSearch}
                      onChange={(event) => setLocationSearch(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') event.preventDefault();
                      }}
                    />
                  </label>
                  <button
                    type="button"
                    className="quiet"
                    onClick={() => onChange({ ...criteria, employer_locations: [] })}
                  >
                    {t('Clear locations')}
                  </button>
                  <div className="location-picker-list">
                    {locationResults.map(({ label, matches }) => (
                      <fieldset key={label}>
                        <legend>{t(label)}</legend>
                        {matches.map(([code, name]) => (
                          <label className="check-option" key={code}>
                            <input
                              type="checkbox"
                              checked={locations.includes(code)}
                              onChange={(event) =>
                                onChange({
                                  ...criteria,
                                  employer_locations: toggleValue(
                                    locations,
                                    code,
                                    event.target.checked,
                                  ),
                                })
                              }
                            />
                            {name}
                          </label>
                        ))}
                      </fieldset>
                    ))}
                    {!locationResults.length && (
                      <p className="field-help">{t('No matching countries or regions.')}</p>
                    )}
                  </div>
                </div>
              </Popup>
            </section>
          )}
          {!guidedSetup && (
            <section className="preferences-group">
              <h3>{t('Employment and job postings')}</h3>
              <fieldset className="preferences-checkboxes">
                <legend>{t('Employment types')}</legend>
                <p>
                  {t(
                    'Leave all unchecked to include every type. Jobs with unclear employment terms can still appear in your inbox.',
                  )}
                </p>
                {employmentTypes.map(([value, label]) => (
                  <label className="check-option" key={value}>
                    <input
                      type="checkbox"
                      checked={selectedEmploymentTypes.includes(value)}
                      onChange={(event) =>
                        onChange({
                          ...criteria,
                          employment_types: toggleValue(
                            selectedEmploymentTypes,
                            value,
                            event.target.checked,
                          ),
                        })
                      }
                    />
                    {t(label)}
                  </label>
                ))}
              </fieldset>
              <WorkspaceSelect
                label={t('Exclude job postings written in')}
                value=""
                onChange={(value) => {
                  if (value)
                    onChange({
                      ...criteria,
                      excluded_posting_languages: [...selectedLanguages, value],
                    });
                }}
                options={languageExclusionOptions}
              />
              <div className="input-chips">
                {selectedLanguages.map((code) => (
                  <Chip
                    key={code}
                    label={languageNames.of(code) || code}
                    removeLabel={t('Remove {name} language exclusion', {
                      name: languageNames.of(code) || code,
                    })}
                    onRemove={() =>
                      onChange({
                        ...criteria,
                        excluded_posting_languages: selectedLanguages.filter(
                          (item) => item !== code,
                        ),
                      })
                    }
                  />
                ))}
              </div>
              <label className="check-option">
                <input
                  type="checkbox"
                  checked={criteria.exclude_local_payroll}
                  aria-describedby="local-payroll-help"
                  onChange={(event) =>
                    onChange({ ...criteria, exclude_local_payroll: event.target.checked })
                  }
                />
                {t('Hide jobs requiring local payroll in my country')}
              </label>
              <p id="local-payroll-help" className="field-help">
                {t(
                  'AI screening applies this filter when the posting explicitly requires local payroll. Jobs that also offer a contract option in your country can still appear.',
                )}
              </p>
            </section>
          )}
        </fieldset>
        <PayPreferences criteria={criteria} onChange={onChange} saving={busy} />
      </form>
      {active && !guidedSetup && (
        <CompanySettings>
          <Tags
            label={t('Preferred employers')}
            help={t(
              "Rolewatch looks for each company's careers page and, when it finds one it can read, reads it with its other job sources. Use Save search preferences to apply these changes.",
            )}
            values={preferredEmployers}
            disabled={busy}
            onChange={(values) => {
              setEmployerDraft({ base: savedEmployers, values });
              save.reset();
            }}
          />
        </CompanySettings>
      )}
      <button
        form="search-preferences-form"
        disabled={busy || loadingSuggestions}
        data-pending-action={loadingSuggestions || undefined}
        aria-busy={busy || undefined}
        type="submit"
      >
        {busy ? t('Saving…') : guidedSetup ? t('Save and continue') : t('Save search preferences')}
      </button>
      {guidedSetup && showTargetError && !terms(criteria.skills).length && (
        <p className="error" role="alert">
          {t('Add at least one target responsibility before continuing.')}
        </p>
      )}
      {save.error && (
        <p className="error" role="alert">
          <ApiErrorText message={save.error.message} />
        </p>
      )}
      {save.isSuccess && <SavedNotice>{t('Search preferences saved.')}</SavedNotice>}
    </section>
  );
}
