import { useFormatLocale, useT, useTranslateText } from './locale-provider';
import { jobMessages } from '../lib/job-messages';
import {
  isClosedApplication,
  jobNextAction,
  jobStatusLabel,
  NOT_APPLIED,
  SUBMITTED,
} from '../lib/job-status';
import { screenOutReason, screeningReasonLabel } from '../lib/screening-reasons';
import { workLocationLabel } from '../lib/work-location';
import type { JobRow } from '../lib/types';
import { WorkspaceIcon } from './workspace-icon';

const yearOnly = { year: 'numeric' } as const;

export function JobDate({
  job,
  compact = false,
  hideLabel = false,
  posting = false,
}: {
  job: JobRow;
  compact?: boolean;
  hideLabel?: boolean;
  /** Only when the opening was posted or found, for the Posted column; never a status change such as a skip. */
  posting?: boolean;
}) {
  const t = useT(jobMessages);
  const dateLocale = useFormatLocale();
  const changed = posting ? null : job.status_changed_at;
  const date = changed || job.posted_at || job.found_at;
  if (!date) return null;
  const label = changed
    ? job.posting_status === 'Closed'
      ? 'Submitted'
      : 'Status updated'
    : job.posted_at
      ? 'Posted'
      : 'Found';
  const timestamp = new Date(date);
  const showYear =
    !compact ||
    timestamp.toLocaleDateString(dateLocale, yearOnly) !==
      new Date().toLocaleDateString(dateLocale, yearOnly);
  return (
    <time dateTime={date}>
      {hideLabel ? <span className="sr-only">{t(label)} </span> : `${t(label)} `}
      {timestamp.toLocaleDateString(dateLocale, {
        month: 'short',
        day: 'numeric',
        year: showYear ? 'numeric' : undefined,
      })}
    </time>
  );
}

export function StatusBadge({ job }: { job: JobRow }) {
  const t = useT(jobMessages);
  const text = useTranslateText(jobMessages);
  const closed = isClosedApplication(job.status);
  let label;
  if (job.screened_out) label = 'Screened out';
  else if (job.status !== NOT_APPLIED)
    label = jobStatusLabel(job.posting_status === 'Closed' ? job.posting_status : job.status);
  else if (job.restored) label = 'Restored';
  else if (job.review_pending || job.outcome === 'needs_review' || job.fit?.location === 'unknown')
    label = 'Needs review';
  if (!label) return null;
  const style = (closed ? job.status : label).toLowerCase().replaceAll(' ', '-');
  return (
    <span className={`tag ${style}`}>
      {label === SUBMITTED && <WorkspaceIcon name="check" />}
      {text(label)}
      {closed && ` · ${t(job.closed_at_stage ?? 'Stage unknown')}`}
      {job.posting_status === 'Posting closed' && ` · ${t(job.posting_status)}`}
    </span>
  );
}

const payPeriods = {
  annual: 'yr',
  monthly: 'mo',
  weekly: 'wk',
  daily: 'day',
  hourly: 'hr',
} as const;

/** The pay in short form, such as `$120–150K/yr`. Pay with no range read from it keeps its published text. */
function JobPay({ job: { pay, salary } }: { job: JobRow }) {
  const t = useT(jobMessages);
  const locale = useFormatLocale();
  if (!pay) return salary ?? t('Pay not disclosed');
  const { minimum, maximum } = pay;
  const amounts = new Intl.NumberFormat(locale, {
    style: 'currency',
    currency: pay.currency,
    notation: 'compact',
    minimumFractionDigits: 0,
    maximumFractionDigits: 1,
  });
  let amount;
  if (minimum === maximum) amount = amounts.format(minimum ?? 0);
  else if (minimum && maximum) amount = amounts.formatRange(minimum, maximum);
  else if (maximum) amount = t('Up to {amount}', { amount: amounts.format(maximum) });
  else amount = t('From {amount}', { amount: amounts.format(minimum ?? 0) });
  return pay.period ? `${amount}/${t(payPeriods[pay.period])}` : amount;
}

export function JobFacts({ job, showDate = true }: { job: JobRow; showDate?: boolean }) {
  const t = useT(jobMessages);
  return (
    <div className="job-facts">
      <span>
        {workLocationLabel(job.work_location, t, true)}&nbsp;· <JobPay job={job} />
      </span>
      {showDate && <JobDate job={job} />}
    </div>
  );
}

export function JobCard({
  job,
  selected,
  onOpen,
  applicationView,
}: {
  job: JobRow;
  selected: boolean;
  onOpen: () => void;
  applicationView: boolean;
}) {
  const t = useT(jobMessages);
  const text = useTranslateText(jobMessages);
  const nextAction = jobNextAction(job);
  const reason = job.screened_out
    ? screenOutReason(job, t)
    : job.skip_reason !== null
      ? job.skip_reason
        ? text(screeningReasonLabel(job.skip_reason))
        : t('No reason given')
      : null;

  return (
    <button
      className={`job-card ${selected ? 'chosen' : ''}`}
      aria-pressed={selected}
      onClick={onOpen}
    >
      <div className="job-row-identity">
        <h3>{job.title}</h3>
        <div className="job-card-heading">
          <span>{job.company}</span>
          {!applicationView && !reason && <StatusBadge job={job} />}
        </div>
        {applicationView && <JobFacts job={job} showDate={false} />}
        {reason && <small className="job-row-reason">{reason}</small>}
        {nextAction && (
          <small className="job-activity">
            {t('Next action')} · {nextAction}
          </small>
        )}
      </div>
      {applicationView ? (
        <>
          <div className="job-row-stage">
            <StatusBadge job={job} />
          </div>
          <div className="job-row-date">
            <JobDate job={job} compact hideLabel={!!job.status_changed_at} />
          </div>
        </>
      ) : (
        <>
          <span className="job-row-location">{workLocationLabel(job.work_location, t, true)}</span>
          <span className="job-row-pay">
            <JobPay job={job} />
          </span>
          <span className="job-row-date">
            <JobDate job={job} compact hideLabel posting />
          </span>
        </>
      )}
    </button>
  );
}
