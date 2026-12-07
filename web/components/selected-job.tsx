import { Popup } from './popup';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { apiQuery } from '../lib/api-client';
import { JobDate, JobFacts, jobLocationLabel, StatusBadge } from './job-card';
import { restoreReasons, skipReasons } from '../lib/screening-reasons';
import { WorkspaceIcon } from './workspace-icon';
import {
  APPLICATION_STAGES,
  NOT_APPLIED,
  SKIPPED,
  STATUSES,
  SUBMITTED,
  isApplicationStage,
  isClosedApplication,
  jobNextAction,
  jobStatusLabel,
  type ApplicationStage,
  type ApplicationStatus,
  type ClosedApplicationStatus,
} from '../lib/job-status';
import { ROLE_LEVEL_LABELS, type Evidence, type JobDetail } from '../lib/types';
import { EvidenceQuote } from './evidence-quote';
import { RetryAlert } from './workflow-feedback';
import { WorkspaceDialog } from './workspace-dialog';
// Keep in sync with the mobile workspace styles.
export const MOBILE_WORKSPACE = '(max-width: 760px)';

export type CompanyAction = 'watch' | 'avoid';
export type ReviewDecision = 'accept' | 'yes' | 'no';
export type JobAction = CompanyAction | ReviewDecision | 'application' | 'skip' | 'restore';

type UpdateApplication = (
  job: JobDetail,
  status: ApplicationStatus,
  closedAtStage?: ApplicationStage | null,
) => void;
type PendingDecision = { job: JobDetail } & (
  { action: 'skip' | 'restore' } | { action: 'close'; outcome: ClosedApplicationStatus }
);

const unclearVerdict = 'Unclear';
const fitLabels = {
  role: { target: 'Matches brief', other: 'Outside brief', unclear: unclearVerdict },
  requirements: { met: 'Met', gaps: 'Some gaps', unknown: unclearVerdict, conflict: 'Conflict' },
  location: { eligible: 'Eligible', excluded: 'Ineligible', unknown: unclearVerdict },
  pay: {
    at_or_above_minimum: 'Cap meets minimum',
    at_or_above_target: 'Cap meets target',
    preferred_currency: 'In preferred currency',
    below_minimum: 'Below minimum',
    unknown: unclearVerdict,
  },
};

function JobFit({ job }: { job: JobDetail }) {
  const {
    role = 'unclear',
    requirements = 'unknown',
    location = 'unknown',
    pay = 'unknown',
  } = job.fit ?? {};
  return (
    <div className="job-fit">
      {job.outcome === 'strong' && <strong>Strong fit</strong>}
      {job.outcome === 'plausible' && <strong>Plausible fit</strong>}
      {job.previous_assessment && <span>Previous assessment</span>}
      <span>Role · {fitLabels.role[role]}</span>
      <span>Requirements · {fitLabels.requirements[requirements]}</span>
      <span>Location · {fitLabels.location[location]}</span>
      <span>Pay · {fitLabels.pay[pay]}</span>
    </div>
  );
}

function ScreeningDecision({
  title,
  reason,
  stage,
  evidence,
}: {
  title: string;
  reason: string;
  stage: string | null;
  evidence: Evidence[];
}) {
  const stages: Record<string, string> = {
    geography: 'Location eligibility',
    eligibility: 'Eligibility rules',
    assessment: 'Fit assessment',
    verification: 'Independent verification',
  };
  return (
    <section className="screening-decision">
      <h3>{title}</h3>
      {stage && <small>{stages[stage] ?? stage}</small>}
      {reason && <p>{reason}</p>}
      {evidence.map((item, index) => (
        <EvidenceQuote key={index} evidence={item} />
      ))}
    </section>
  );
}

function reasonOptions(options: Record<string, string>) {
  return Object.entries(options).map(([value, label]) => (
    <option key={value} value={value}>
      {label}
    </option>
  ));
}

export function SelectedJob({
  id,
  title,
  inInbox,
  applicationView,
  openDescription,
  busy,
  pendingAction,
  actionError,
  actionFeedback,
  onClose,
  onSelectPosting,
  onReview,
  onApplication,
  onDecide,
  onCompanyAction,
}: {
  id: string;
  title?: string;
  inInbox: boolean;
  applicationView: boolean;
  openDescription: boolean;
  busy: boolean;
  pendingAction?: JobAction;
  actionError: string;
  onClose: () => void;
  onSelectPosting: (id: string) => void;
  actionFeedback: ReactNode;
  onReview: (job: JobDetail, decision: ReviewDecision) => void;
  onApplication: UpdateApplication;
  onDecide: (
    action: 'skip' | 'restore',
    reason: string,
    id: string,
    version: string,
    status: ApplicationStatus,
  ) => void;
  onCompanyAction?: (job: JobDetail, action: CompanyAction) => void;
}) {
  const detail = useRef<HTMLElement>(null);
  const {
    data: job,
    error,
    isPlaceholderData,
    refetch,
  } = useQuery({
    ...apiQuery<JobDetail>(`jobs/${id}`, ['job', id]),
    placeholderData: (previousJob) =>
      previousJob && !window.matchMedia(MOBILE_WORKSPACE).matches ? previousJob : undefined,
    refetchOnWindowFocus: ({ state }) => Boolean(state.data),
    refetchOnReconnect: ({ state }) => Boolean(state.data),
  });

  useEffect(() => {
    if (!window.matchMedia(MOBILE_WORKSPACE).matches) return;
    detail.current?.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }, []);

  const loadedId = job?.id;
  useEffect(() => {
    if (window.matchMedia(MOBILE_WORKSPACE).matches) {
      if (actionError) window.scrollTo(0, 0);
    } else {
      detail.current?.scrollTo(0, 0);
    }
  }, [actionError, loadedId]);

  return (
    <aside
      ref={detail}
      className="job-detail"
      aria-label="Job details"
      tabIndex={job ? 0 : -1}
      data-pending-action={busy || undefined}
    >
      {actionError && (
        <div className="error" role="alert">
          {actionError}
        </div>
      )}
      {error && (
        <RetryAlert error={error.message} onRetry={() => void refetch({ cancelRefetch: false })} />
      )}
      <div className="job-detail-heading">
        <button className="icon-button mobile-close" aria-label="Close details" onClick={onClose}>
          <WorkspaceIcon name="back" />
        </button>
        {isPlaceholderData ? (
          <span role="status">Loading {title ?? 'job details'}…</span>
        ) : (
          job && (
            <>
              <span className="job-company">{job.company}</span>
              {(!applicationView || job.posting_status || isClosedApplication(job.status)) && (
                <StatusBadge job={job} />
              )}
            </>
          )
        )}
      </div>
      {job ? (
        <div className="job-detail-content" inert={isPlaceholderData}>
          <JobPanel
            key={job.id}
            job={job}
            inInbox={inInbox}
            applicationView={applicationView}
            openDescription={openDescription && job.id === id}
            busy={busy}
            pendingAction={pendingAction}
            actionFeedback={actionFeedback}
            onReview={(decision) => onReview(job, decision)}
            onApplication={onApplication}
            onSelectPosting={onSelectPosting}
            onSkip={(...decision) => onDecide('skip', ...decision)}
            onRestore={(...decision) => onDecide('restore', ...decision)}
            onCompanyAction={onCompanyAction}
          />
        </div>
      ) : (
        !error && <p role="status">Loading job details…</p>
      )}
    </aside>
  );
}

function JobPanel({
  job,
  inInbox,
  applicationView,
  openDescription,
  busy,
  pendingAction,
  actionFeedback,
  onReview,
  onRestore,
  onSkip,
  onApplication,
  onSelectPosting,
  onCompanyAction,
}: {
  job: JobDetail;
  inInbox: boolean;
  applicationView: boolean;
  openDescription: boolean;
  busy: boolean;
  pendingAction?: JobAction;
  actionFeedback: ReactNode;
  onReview: (decision: ReviewDecision) => void;
  onRestore: (reason: string, id: string, version: string, status: ApplicationStatus) => void;
  onSkip: (reason: string, id: string, version: string, status: ApplicationStatus) => void;
  onApplication: UpdateApplication;
  onSelectPosting: (id: string) => void;
  onCompanyAction?: (job: JobDetail, action: CompanyAction) => void;
}) {
  const [pending, setPending] = useState<PendingDecision | null>(null);
  const [decisionValue, setDecisionValue] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Discard dialog state when the saved job version changes.
    setPending(null);
  }, [job.id, job.version]);
  const prompt = (action: 'skip' | 'restore') => {
    setDecisionValue('');
    setPending({ action, job });
  };
  const promptOutcome = (outcome: ClosedApplicationStatus) => {
    setDecisionValue(isApplicationStage(job.status) ? job.status : (job.closed_at_stage ?? ''));
    setPending({ action: 'close', job, outcome });
  };
  function closeDecision() {
    dialog.current?.close();
    setPending(null);
  }
  const nextAction = jobNextAction(job);
  const factNames = new Map(job.profile_facts.map((fact) => [fact.id, fact.text]));
  const unacted = job.status === NOT_APPLIED;
  const inReview = unacted && !job.screened_out && !job.listing_closed;
  const evidence = job.evidence.filter((item) => item.fact_ids.some((id) => factNames.has(id)));
  const needsReview = unacted && job.review_pending && !job.listing_closed;
  const canRestore = job.screened_out || job.status === SKIPPED;
  const original = job.restored_screening;
  const roleLevel = job.role_level;
  const locationSource =
    inInbox && job.location_source === job.posting_url ? null : job.location_source;
  const locationSummarized = !!job.location && jobLocationLabel(job) !== job.location;
  const showFullLocation = !inInbox || locationSummarized;
  const closingOutcome = isClosedApplication(job.status) ? job.status : null;
  const statuses = STATUSES.filter(
    (status) => status !== SKIPPED || unacted || job.status === status,
  );
  const statusPicker = (
    <label className="job-status-field">
      {job.posting_status ? 'Application stage' : 'Job status'}
      <select
        className="control-picker"
        value={job.status}
        disabled={busy}
        onChange={(event) => {
          const status = statuses.find((value) => value === event.target.value);
          if (!status) return;
          if (isClosedApplication(status)) promptOutcome(status);
          else if (status === SKIPPED) prompt('skip');
          else if (job.status === SKIPPED && status === NOT_APPLIED) prompt('restore');
          else onApplication(job, status);
        }}
      >
        {statuses.map((status) => (
          <option key={status} value={status}>
            {jobStatusLabel(status)}
          </option>
        ))}
      </select>
    </label>
  );
  const companyActions = onCompanyAction && job.company.trim() && (
    <>
      <button
        type="button"
        disabled={busy}
        aria-busy={pendingAction === 'watch' || undefined}
        onClick={() => onCompanyAction(job, 'watch')}
      >
        Watch company
      </button>
      <button
        type="button"
        disabled={busy}
        aria-busy={pendingAction === 'avoid' || undefined}
        onClick={() => onCompanyAction(job, 'avoid')}
      >
        Avoid company
      </button>
    </>
  );
  const assessment = (
    <>
      <JobFit job={job} />
      {job.previous_assessment && (
        <p className="field-help">
          This is the previous screening result. It may reflect earlier search preferences or
          posting details.
        </p>
      )}
    </>
  );
  return (
    <>
      {pending && pending.job.id === job.id && pending.job.version === job.version && (
        <WorkspaceDialog
          dialogRef={dialog}
          titleId="decision-title"
          onClose={() => setPending(null)}
        >
          <form
            onSubmit={(event) => {
              event.preventDefault();
              closeDecision();
              const { job: openedJob, action } = pending;
              if (action === 'close')
                onApplication(
                  openedJob,
                  pending.outcome,
                  isApplicationStage(decisionValue) ? decisionValue : null,
                );
              else
                (action === 'skip' ? onSkip : onRestore)(
                  decisionValue,
                  openedJob.id,
                  openedJob.version,
                  openedJob.status,
                );
            }}
          >
            <h2 id="decision-title">
              {pending.action === 'close'
                ? jobStatusLabel(pending.outcome)
                : pending.action === 'skip'
                  ? 'Skip this role?'
                  : 'Restore this role?'}
            </h2>
            <p>
              {pending.job.title} at {pending.job.company}
            </p>
            <label>
              {pending.action === 'close' ? 'Stage at close' : 'Reason (optional)'}
              <select
                value={decisionValue}
                onChange={(event) => setDecisionValue(event.target.value)}
              >
                {pending.action === 'close' ? (
                  <>
                    <option value="">Stage unknown</option>
                    {APPLICATION_STAGES.map((stage) => (
                      <option key={stage}>{stage}</option>
                    ))}
                  </>
                ) : (
                  <>
                    <option value="">No reason</option>
                    {reasonOptions(pending.action === 'skip' ? skipReasons : restoreReasons)}
                  </>
                )}
              </select>
            </label>
            <div className="dialog-actions">
              <button type="button" className="quiet" onClick={closeDecision}>
                Cancel
              </button>
              <button type="submit" disabled={busy}>
                {pending.action === 'close'
                  ? 'Save outcome'
                  : pending.action === 'skip'
                    ? 'Skip role'
                    : 'Restore to inbox'}
              </button>
            </div>
          </form>
        </WorkspaceDialog>
      )}
      <h2>{job.title}</h2>
      {job.listing_closed && !job.posting_status && (
        <p className="uncertain">The employer has closed this opening.</p>
      )}
      {applicationView && !locationSummarized ? (
        <div className="job-detail-meta">
          <JobDate job={job} />
        </div>
      ) : (
        <JobFacts job={job} />
      )}
      {job.screened_out && (
        <ScreeningDecision
          title="Screened out"
          reason={job.reason}
          stage={job.screening_stage}
          evidence={job.evidence}
        />
      )}
      {original?.restored_from === 'skipped' && !job.has_live_source && (
        <p className="uncertain">
          Restored from your history. The current availability of this posting is unconfirmed.
        </p>
      )}
      {original?.restored_from === 'skipped' && !job.has_current_assessment && (
        <p>This posting has no saved assessment.</p>
      )}
      {original?.outcome && (
        <details className="posting">
          <summary>Original screening before restore</summary>
          <ScreeningDecision
            title={original.outcome === 'needs_review' ? 'Screening notes' : 'Screened out'}
            reason={original.reason}
            stage={original.screening_stage}
            evidence={original.evidence}
          />
        </details>
      )}
      <div className="application-actions" aria-label="Application actions">
        {applicationView && statusPicker}
        {canRestore && (
          <>
            <button
              disabled={busy}
              aria-busy={pendingAction === 'restore' || undefined}
              onClick={() => void onRestore('', job.id, job.version, job.status)}
            >
              Restore to inbox
            </button>
            <button className="quiet" disabled={busy} onClick={() => prompt('restore')}>
              Restore with reason
            </button>
          </>
        )}
        {inReview && !!job.alternate_postings?.length && (
          <label className="job-status-field">
            Job posting
            <select
              className="control-picker"
              value={job.id}
              disabled={busy}
              onChange={(event) => onSelectPosting(event.target.value)}
            >
              <option value={job.id}>{job.title} (selected)</option>
              {job.alternate_postings.map((posting, index) => (
                <option key={posting.id} value={posting.id}>
                  {posting.title} ({posting.location || `alternate ${index + 1}`})
                </option>
              ))}
            </select>
          </label>
        )}
        {job.posting_url && (
          <a
            className={
              canRestore || applicationView || job.listing_closed
                ? 'button-link quiet'
                : 'button-link'
            }
            href={job.posting_url}
            target="_blank"
            rel="noreferrer"
          >
            {job.listing_closed && !job.posting_status ? 'View original posting' : 'View job post'}{' '}
            <WorkspaceIcon name="externalLink" />
            <span className="sr-only"> (opens in a new tab)</span>
          </a>
        )}
        {inReview && (
          <>
            <button
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'application' || undefined}
              onClick={() => onApplication(job, SUBMITTED)}
            >
              Mark applied
            </button>
            <button
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'skip' || undefined}
              onClick={() => prompt('skip')}
            >
              Skip
            </button>
          </>
        )}
        {!inInbox && closingOutcome && (
          <button className="quiet" disabled={busy} onClick={() => promptOutcome(closingOutcome)}>
            Edit closing stage
          </button>
        )}
        {applicationView && companyActions && (
          <Popup className="job-company-menu">
            <summary aria-label={`Company actions for ${job.company}`}>
              Company <WorkspaceIcon name="chevronDown" />
            </summary>
            <div className="popup-panel">{companyActions}</div>
          </Popup>
        )}
      </div>
      {!applicationView && !inInbox && !inReview && statusPicker}
      {!applicationView && companyActions && (
        <div
          className="company-actions"
          role="group"
          aria-label={`Company actions for ${job.company}`}
        >
          {companyActions}
        </div>
      )}
      {actionFeedback}
      {nextAction && (
        <p className="job-activity">
          <strong>Next action</strong> · {nextAction}
        </p>
      )}
      {!applicationView && assessment}
      {inReview &&
        original?.version !== job.version &&
        (roleLevel || (!needsReview && job.reason)) && (
          <section className="job-outcome">
            <h3>{job.outcome === 'needs_review' ? 'Screening notes' : 'Why this role matched'}</h3>
            {!needsReview && job.reason && <p>{job.reason}</p>}
            {roleLevel && (
              <>
                <p>
                  {ROLE_LEVEL_LABELS[roleLevel.level]} ·{' '}
                  {roleLevel.matches_target ? 'Matches target level' : 'Outside target levels'}
                </p>
                <blockquote>{roleLevel.quote}</blockquote>
              </>
            )}
          </section>
        )}
      {inReview && job.profile_question && (
        <div className="posting" role="group" aria-labelledby="profile-question">
          <strong id="profile-question">
            Do you have experience with {job.profile_question.experience}?
          </strong>
          <p>Your answer updates your profile.</p>
          <div className="profile-answer-actions">
            <button
              type="button"
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'yes' || undefined}
              onClick={() => onReview('yes')}
            >
              Yes
            </button>
            <button
              type="button"
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'no' || undefined}
              onClick={() => onReview('no')}
            >
              No
            </button>
          </div>
        </div>
      )}
      {unacted && job.review_question && (needsReview || job.previous_assessment) && (
        <div className="uncertain">
          <b>Before applying</b>
          <p>{job.review_question}</p>
          {needsReview && (
            <button
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'accept' || undefined}
              onClick={() => onReview('accept')}
            >
              Keep job
            </button>
          )}
        </div>
      )}
      {unacted && job.uncertainties.length > 0 && (
        <details className="posting">
          <summary>Things to confirm</summary>
          {job.uncertainties.map((item, index) => (
            <p key={index}>{item}</p>
          ))}
        </details>
      )}
      {unacted && !job.screened_out && evidence.length > 0 && (
        <details className="posting">
          <summary>Relevant experience</summary>
          {evidence.map((item, index) => (
            <blockquote key={`${index}-${item.quote}`}>
              <p>“{item.quote}”</p>
              <small>
                {item.fact_ids
                  .map((id) => factNames.get(id))
                  .filter(Boolean)
                  .join(' · ')}
              </small>
            </blockquote>
          ))}
        </details>
      )}
      {(showFullLocation || locationSource || job.hq_evidence) && (
        <details className="posting" open={!inInbox && !locationSummarized}>
          <summary>{inInbox ? 'Location evidence' : 'Location and compensation'}</summary>
          <dl className="posting-facts">
            {(showFullLocation || locationSource) && (
              <>
                <dt>{applicationView ? 'Location' : 'Work location'}</dt>
                <dd>
                  {showFullLocation && (job.location || 'Location unclear')}
                  {showFullLocation && locationSource && ' '}
                  {locationSource && (
                    <a
                      href={locationSource}
                      target="_blank"
                      rel="noreferrer"
                      aria-label="Work location source"
                    >
                      Source
                    </a>
                  )}
                </dd>
              </>
            )}
            {!inInbox && (
              <>
                <dt>{applicationView ? 'Published pay' : 'Published compensation'}</dt>
                <dd>{job.salary ?? 'Not disclosed'}</dd>
              </>
            )}
            {job.hq_evidence && (
              <>
                <dt>Employer headquarters</dt>
                <dd>
                  {job.hq_evidence}
                  {job.hq_source && (
                    <>
                      {' '}
                      <a
                        href={job.hq_source}
                        target="_blank"
                        rel="noreferrer"
                        aria-label="Employer headquarters source"
                      >
                        Source
                      </a>
                    </>
                  )}
                </dd>
              </>
            )}
          </dl>
        </details>
      )}
      {applicationView && (
        <details className="posting job-assessment">
          <summary>
            {job.previous_assessment ? 'Previous screening' : 'Screening assessment'}
          </summary>
          {assessment}
          {job.reason && <p>{job.reason}</p>}
          {job.evidence.map((item, index) => (
            <EvidenceQuote key={index} evidence={item} />
          ))}
        </details>
      )}
      {job.description && (
        <details className="posting" open={openDescription || undefined}>
          <summary>Full job description</summary>
          <p className="description">{job.description}</p>
        </details>
      )}
    </>
  );
}
