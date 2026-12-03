import { useState } from 'react';
import { isClosedApplication, jobStatusLabel, type JobFacetOption, type JobRow } from './types';
import { Popup } from './popup';
import { WorkspaceIcon } from './workspace-icon';

export function JobFacet({ label, options, selected, onChange, searchable = false }: {
  label: string; options?: JobFacetOption[]; selected: string[];
  onChange: (values: string[]) => void; searchable?: boolean;
}) {
  const [search, setSearch] = useState('');
  const missing = selected.filter((value) => !options?.some((option) => option.value === value));
  const choices = [...(options ?? []), ...missing.map((value) => ({ value, count: 0 }))]
    .filter(({ value }) => jobStatusLabel(value).toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  return <Popup className="job-facet" name="job-facets"
    onToggle={(event) => { if (!event.currentTarget.open) setSearch(''); }}>
    <summary aria-label={label + (selected.length ? `, ${selected.length} selected` : '')}>
      {label}
      {selected.length > 0 && <span className="filter-count" aria-hidden="true">{selected.length}</span>}
      <WorkspaceIcon name="chevronDown" />
    </summary>
    <div className="popup-panel facet-menu">
      <div className="facet-heading">
        <strong>{label}</strong>
        {selected.length > 0 && <button type="button" aria-label={`Clear ${label.toLowerCase()} filter`} onClick={(event) => {
          event.currentTarget.closest('details')?.querySelector('summary')?.focus();
          onChange([]);
        }}>Clear</button>}
      </div>
      {searchable && <input type="search" aria-label={`Search ${label.toLowerCase()} options`} placeholder="Search options"
        value={search} onChange={(event) => setSearch(event.currentTarget.value)} />}
      <div className="facet-options">
        {choices.length ? choices.map(({ value, count }) => <label key={value}>
          <input type="checkbox" checked={selected.includes(value)} disabled={count === 0 && !selected.includes(value)}
            onChange={(event) => onChange(event.currentTarget.checked ? [...selected, value] : selected.filter((item) => item !== value))} />
          <span>{jobStatusLabel(value)}</span>{options && <span className="facet-count">{count}</span>}
        </label>) : <p>{options ? 'No options' : 'Loading options…'}</p>}
      </div>
    </div>
  </Popup>;
}

export function JobDate({ job }: { job: JobRow }) {
  const date = job.status_changed_at || job.posted_at || job.found_at;
  if (!date) return null;
  const label = job.status_changed_at ? 'Status updated' : job.posted_at ? 'Posted' : 'Found';
  return <time dateTime={date}>{label} {new Date(date).toLocaleDateString(undefined, {
    month: 'short', day: 'numeric', year: 'numeric',
  })}</time>;
}

export function StatusBadge({ job }: { job: JobRow }) {
  const closed = isClosedApplication(job.status);
  const label = job.screened_out ? 'Screened out' : job.status !== 'Not applied yet' ? jobStatusLabel(job.status) :
    job.restored ? 'Restored' : job.review_pending ? 'Needs review' : 'Ready to review';
  const style = (closed ? job.status : label).toLowerCase().replaceAll(' ', '-');
  return <span className={`tag ${style}`}>{label === 'Submitted' && <WorkspaceIcon name="check" />}{label}{closed && job.closed_at_stage !== undefined && ` · ${job.closed_at_stage ?? 'Stage unknown'}`}</span>;
}

const unclearVerdict = 'Unclear';
const fitLabels = {
  role: { target: 'Matches brief', other: 'Outside brief', unclear: unclearVerdict },
  requirements: { met: 'Met', gaps: 'Some gaps', unknown: unclearVerdict, conflict: 'Conflict' },
  location: { eligible: 'Eligible', excluded: 'Ineligible', unknown: unclearVerdict },
  pay: { at_or_above_minimum: 'Cap meets minimum', at_or_above_target: 'Cap meets target',
    preferred_currency: 'In preferred currency', below_minimum: 'Below minimum', unknown: unclearVerdict },
};

export function JobFit({ job }: { job: JobRow }) {
  const { role = 'unclear', requirements = 'unknown', location = 'unknown', pay = 'unknown' } = job.fit ?? {};
  return <div className="job-fit">
    {job.outcome === 'strong' && <strong>Strong fit</strong>}
    {job.outcome === 'plausible' && <strong>Plausible fit</strong>}
    {job.previous_assessment && <span>Previous assessment</span>}
    <span>Role · {fitLabels.role[role]}</span>
    <span>Requirements · {fitLabels.requirements[requirements]}</span>
    <span>Location · {fitLabels.location[location]}</span>
    <span>Pay · {fitLabels.pay[pay]}</span>
  </div>;
}

export function JobCard({ job, selected, onOpen }: { job: JobRow; selected: boolean; onOpen: () => void }) {
  const unacted = job.status === 'Not applied yet';
  const needsReview = unacted && job.review_pending;
  return <button className={`job ${selected ? 'chosen' : ''}`} aria-pressed={selected} onClick={onOpen}>
    <div className="jobtop"><span>{job.company}</span><StatusBadge job={job} /></div>
    <h3>{job.title}</h3><div className="jobmeta"><span>{job.location || 'Location unknown'}</span><span>{job.salary || 'Pay undisclosed'}</span><JobDate job={job} /></div>
    <JobFit job={job} />
    {unacted && !needsReview && job.reason && <p>{job.reason}</p>}
    {!unacted && !isClosedApplication(job.status) && job.next_action && <small className="job-activity">Next action · {job.next_action}</small>}
  </button>;
}
