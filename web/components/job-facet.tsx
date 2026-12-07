import { useT } from './locale-provider';
import { jobMessages } from '../lib/job-messages';
import { useState } from 'react';
import { toggleValue } from './input-controls';
import { Popup } from './popup';
import type { JobFacetOption } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';

export function JobFacet({
  label,
  options,
  optionsFailed,
  selected,
  onChange,
  searchable = false,
  optionLabel = (value) => value,
}: {
  label: string;
  options?: JobFacetOption[];
  optionsFailed: boolean;
  selected: string[];
  onChange: (values: string[]) => void;
  searchable?: boolean;
  optionLabel?: (value: string) => string;
}) {
  const t = useT(jobMessages);
  const [search, setSearch] = useState('');
  const missing = selected.filter((value) => !options?.some((option) => option.value === value));
  const choices = [...(options ?? []), ...missing.map((value) => ({ value, count: 0 }))].filter(
    ({ value }) =>
      optionLabel(value).toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()),
  );
  const unavailableMessage = t(optionsFailed ? 'Could not load options' : 'Loading options…');
  return (
    <Popup
      className="job-facet"
      name="job-facets"
      onToggle={(event) => {
        if (!event.currentTarget.open) setSearch('');
      }}
    >
      <summary
        aria-label={
          label + (selected.length ? `, ${t('{count} selected', { count: selected.length })}` : '')
        }
      >
        {label}
        {selected.length > 0 && (
          <span className="filter-count" aria-hidden="true">
            {selected.length}
          </span>
        )}
        <WorkspaceIcon name="chevronDown" />
      </summary>
      <div className="popup-panel facet-menu">
        <div className="facet-heading">
          <strong>{label}</strong>
          {selected.length > 0 && (
            <button
              type="button"
              aria-label={t('Clear {label} filter', { label: label.toLocaleLowerCase() })}
              onClick={(event) => {
                event.currentTarget.closest('details')?.querySelector('summary')?.focus();
                onChange([]);
              }}
            >
              {t('Clear')}
            </button>
          )}
        </div>
        {searchable && (
          <input
            type="search"
            aria-label={t('Search {label} options', { label: label.toLocaleLowerCase() })}
            placeholder={t('Search options')}
            value={search}
            onChange={(event) => setSearch(event.currentTarget.value)}
          />
        )}
        <div className="facet-options">
          {choices.map(({ value, count }) => (
            <label key={value}>
              <input
                type="checkbox"
                checked={selected.includes(value)}
                disabled={count === 0 && !selected.includes(value)}
                onChange={(event) =>
                  onChange(toggleValue(selected, value, event.currentTarget.checked))
                }
              />
              <span>{optionLabel(value)}</span>
              {count > 0 && <span className="facet-count">{count}</span>}
            </label>
          ))}
          {(!options || !choices.length) && (
            <p role="status">{options ? t('No options') : unavailableMessage}</p>
          )}
        </div>
      </div>
    </Popup>
  );
}
