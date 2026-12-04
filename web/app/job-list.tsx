import { useState } from 'react';
import { isClosedApplication, jobStatusLabel, type JobFacetOption, type JobRow } from './types';
import { Popup } from './popup';
import { WorkspaceIcon } from './workspace-icon';

export function JobFacet({
  label,
  options,
  selected,
  onChange,
  searchable = false,
}: {
  label: string;
  options?: JobFacetOption[];
  selected: string[];
  onChange: (values: string[]) => void;
  searchable?: boolean;
}) {
  const [search, setSearch] = useState('');
  const missing = selected.filter((value) => !options?.some((option) => option.value === value));
  const choices = [...(options ?? []), ...missing.map((value) => ({ value, count: 0 }))].filter(
    ({ value }) =>
      jobStatusLabel(value).toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()),
  );
  return (
    <Popup
      className="job-facet"
      name="job-facets"
      onToggle={(event) => {
        if (!event.currentTarget.open) setSearch('');
      }}
    >
      <summary aria-label={label + (selected.length ? `, ${selected.length} selected` : '')}>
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
              aria-label={`Clear ${label.toLowerCase()} filter`}
              onClick={(event) => {
                event.currentTarget.closest('details')?.querySelector('summary')?.focus();
                onChange([]);
              }}
            >
              Clear
            </button>
          )}
        </div>
        {searchable && (
          <input
            type="search"
            aria-label={`Search ${label.toLowerCase()} options`}
            placeholder="Search options"
            value={search}
            onChange={(event) => setSearch(event.currentTarget.value)}
          />
        )}
        <div className="facet-options">
          {choices.length ? (
            choices.map(({ value, count }) => (
              <label key={value}>
                <input
                  type="checkbox"
                  checked={selected.includes(value)}
                  disabled={count === 0 && !selected.includes(value)}
                  onChange={(event) =>
                    onChange(
                      event.currentTarget.checked
                        ? [...selected, value]
                        : selected.filter((item) => item !== value),
                    )
                  }
                />
                <span>{jobStatusLabel(value)}</span>
                {options && <span className="facet-count">{count}</span>}
              </label>
            ))
          ) : (
            <p>{options ? 'No options' : 'Loading options…'}</p>
          )}
        </div>
      </div>
    </Popup>
  );
}

const yearOnly = { year: 'numeric' } as const;

function JobDate({ job, compact }: { job: JobRow; compact: boolean }) {
  const date = job.status_changed_at || job.posted_at || job.found_at;
  if (!date) return null;
  const label = job.status_changed_at ? 'Status updated' : job.posted_at ? 'Posted' : 'Found';
  const timestamp = new Date(date);
  const showYear =
    !compact ||
    timestamp.toLocaleDateString(undefined, yearOnly) !==
      new Date().toLocaleDateString(undefined, yearOnly);
  return (
    <time dateTime={date}>
      {label}{' '}
      {timestamp.toLocaleDateString(undefined, {
        month: 'short',
        day: 'numeric',
        year: showYear ? 'numeric' : undefined,
      })}
    </time>
  );
}

export function StatusBadge({ job }: { job: JobRow }) {
  const closed = isClosedApplication(job.status);
  const label = job.screened_out
    ? 'Screened out'
    : job.status !== 'Not applied yet'
      ? jobStatusLabel(job.status)
      : job.restored
        ? 'Restored'
        : job.review_pending
          ? 'Needs review'
          : null;
  if (!label) return null;
  const style = (closed ? job.status : label).toLowerCase().replaceAll(' ', '-');
  return (
    <span className={`tag ${style}`}>
      {label === 'Submitted' && <WorkspaceIcon name="check" />}
      {label}
      {closed &&
        job.closed_at_stage !== undefined &&
        ` · ${job.closed_at_stage ?? 'Stage unknown'}`}
    </span>
  );
}

export function JobFacts({ job, compact = false }: { job: JobRow; compact?: boolean }) {
  return (
    <div className="jobmeta">
      <span>
        {job.location || 'Location unknown'}&nbsp;· {job.salary ?? 'Pay not disclosed'}
      </span>
      <JobDate job={job} compact={compact} />
    </div>
  );
}

export function JobCard({
  job,
  selected,
  onOpen,
}: {
  job: JobRow;
  selected: boolean;
  onOpen: () => void;
}) {
  const unacted = job.status === 'Not applied yet';
  return (
    <button className={`job ${selected ? 'chosen' : ''}`} aria-pressed={selected} onClick={onOpen}>
      <h3>{job.title}</h3>
      <div className="jobtop">
        <span>{job.company}</span>
        <StatusBadge job={job} />
      </div>
      <JobFacts job={job} compact />
      {!unacted && !isClosedApplication(job.status) && job.next_action && (
        <small className="job-activity">Next action · {job.next_action}</small>
      )}
    </button>
  );
}
