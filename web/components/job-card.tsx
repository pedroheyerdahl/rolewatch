import {
  ASSESSMENT_UNAVAILABLE,
  isClosedApplication,
  jobNextAction,
  jobStatusLabel,
  NOT_APPLIED,
  SUBMITTED,
} from '../lib/job-status';
import { screeningReasonLabel } from '../lib/screening-reasons';
import type { JobRow } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';

const yearOnly = { year: 'numeric' } as const;

function JobDate({ job, compact }: { job: JobRow; compact: boolean }) {
  const date = job.status_changed_at || job.posted_at || job.found_at;
  if (!date) return null;
  const label = job.status_changed_at
    ? job.posting_status === 'Closed'
      ? 'Submitted'
      : 'Status updated'
    : job.posted_at
      ? 'Posted'
      : 'Found';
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
  let label;
  if (job.screened_out) label = 'Screened out';
  else if (job.status !== NOT_APPLIED)
    label = jobStatusLabel(job.posting_status === 'Closed' ? job.posting_status : job.status);
  else if (job.outcome === 'error') label = ASSESSMENT_UNAVAILABLE;
  else if (job.restored) label = 'Restored';
  else if (job.review_pending) label = 'Needs review';
  if (!label) return null;
  const style = (closed ? job.status : label).toLowerCase().replaceAll(' ', '-');
  return (
    <span className={`tag ${style}`}>
      {label === SUBMITTED && <WorkspaceIcon name="check" />}
      {label}
      {closed && ` · ${job.closed_at_stage ?? 'Stage unknown'}`}
      {job.posting_status === 'Posting closed' && ` · ${job.posting_status}`}
    </span>
  );
}

export function JobFacts({ job, compact = false }: { job: JobRow; compact?: boolean }) {
  return (
    <div className="job-facts">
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
  const nextAction = jobNextAction(job);
  return (
    <button
      className={`job-card ${selected ? 'chosen' : ''}`}
      aria-pressed={selected}
      onClick={onOpen}
    >
      <h3>{job.title}</h3>
      <div className="job-card-heading">
        <span>{job.company}</span>
        {job.skip_reason !== undefined ? (
          <span className="skip-reason">
            {job.skip_reason ? screeningReasonLabel(job.skip_reason) : 'No reason given'}
          </span>
        ) : (
          <StatusBadge job={job} />
        )}
      </div>
      <JobFacts job={job} compact />
      {nextAction && <small className="job-activity">Next action · {nextAction}</small>}
    </button>
  );
}
