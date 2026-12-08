import { useT, useTranslateText } from './locale-provider';
import { jobMessages } from '../lib/job-messages';
import { Popup } from './popup';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { apiQuery, send } from '../lib/api-client';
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
import { ApiErrorText, RetryAlert } from './workflow-feedback';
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
    preferred_currency: 'In preferred currency',
    below_minimum: 'Below minimum',
    unknown: unclearVerdict,
  },
} as const;

function JobFit({ job }: { job: JobDetail }) {
  const t = useT(jobMessages);
  const {
    role = 'unclear',
    requirements = 'unknown',
    location = 'unknown',
    pay = 'unknown',
  } = job.fit ?? {};
  return (
    <div className="job-fit">
      {job.outcome === 'strong' && <strong>{t('Strong fit')}</strong>}
      {job.outcome === 'plausible' && <strong>{t('Plausible fit')}</strong>}
      {job.previous_assessment && <span>{t('Previous assessment')}</span>}
      <span>
        {t('Role')} · {t(fitLabels.role[role])}
      </span>
      <span>
        {t('Requirements')} · {t(fitLabels.requirements[requirements])}
      </span>
      <span>
        {t('Location')} · {t(fitLabels.location[location])}
      </span>
      <span>
        {t('Pay')} · {t(fitLabels.pay[pay])}
      </span>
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
  const text = useTranslateText(jobMessages);
  const stages: Record<string, string> = {
    geography: 'Location eligibility',
    eligibility: 'Eligibility rules',
    assessment: 'Fit assessment',
    verification: 'Independent verification',
  };
  return (
    <section className="screening-decision">
      <h3>{title}</h3>
      {stage && <small>{text(stages[stage] ?? stage)}</small>}
      {reason && <p>{reason}</p>}
      {evidence.map((item, index) => (
        <EvidenceQuote key={index} evidence={item} />
      ))}
    </section>
  );
}

function reasonOptions(options: Record<string, string>, t: (value: string) => string) {
  return Object.entries(options).map(([value, label]) => (
    <option key={value} value={value}>
      {t(label)}
    </option>
  ));
}

export function SelectedJob({
  id,
  title,
  inInbox,
  applicationView,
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
  const t = useT(jobMessages);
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
  const inReview = job?.status === NOT_APPLIED && !job.screened_out;
  const clickedPosting = inInbox && inReview && Boolean(job.posting_clicked_at);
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
      aria-label={t('Job details')}
      tabIndex={job ? 0 : -1}
      data-pending-action={busy || undefined}
    >
      {actionError && (
        <div className="error" role="alert">
          <ApiErrorText message={actionError} />
        </div>
      )}
      {error && (
        <RetryAlert error={error.message} onRetry={() => void refetch({ cancelRefetch: false })} />
      )}
      <div className="job-detail-heading">
        <button
          className="icon-button mobile-close"
          aria-label={t('Close details')}
          onClick={onClose}
        >
          <WorkspaceIcon name="back" />
        </button>
        {isPlaceholderData ? (
          <span role="status">{t('Loading {title}…', { title: title ?? t('job details') })}</span>
        ) : (
          job && (
            <>
              <span className="job-company">{job.company}</span>
              {(!applicationView || job.posting_status || isClosedApplication(job.status)) && (
                <StatusBadge job={job} />
              )}
              {clickedPosting && (
                <span className="application-click-status">{t('Clicked Apply')}</span>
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
            inReview={inReview}
            clickedPosting={clickedPosting}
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
        !error && <p role="status">{t('Loading job details…')}</p>
      )}
    </aside>
  );
}

function JobPanel({
  job,
  inInbox,
  applicationView,
  inReview,
  clickedPosting,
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
  inReview: boolean;
  clickedPosting: boolean;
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
  const t = useT(jobMessages);
  const text = useTranslateText(jobMessages);
  const [pending, setPending] = useState<PendingDecision | null>(null);
  const [decisionValue, setDecisionValue] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const postingLink = useRef<HTMLAnchorElement>(null);
  const applicationQuestion = useRef<HTMLHeadingElement>(null);
  const applicationQuestionId = useId();
  const queryClient = useQueryClient();
  const postingClick = useMutation({
    mutationFn: async (action: 'open' | 'dismiss') => {
      const click = await send<
        Pick<JobDetail, 'posting_clicked_at' | 'application_prompt_dismissed'>
      >(`jobs/${job.id}/posting-click`, 'PATCH', { action });
      const jobKey = ['job', job.id];
      await queryClient.cancelQueries({ queryKey: jobKey });
      queryClient.setQueryData<JobDetail>(
        jobKey,
        (current) =>
          current && {
            ...current,
            posting_clicked_at: click.posting_clicked_at,
            application_prompt_dismissed:
              current.application_prompt_dismissed || click.application_prompt_dismissed,
          },
      );
    },
  });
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
  const canConfirmApplication = inInbox && inReview;
  const askIfApplied = clickedPosting && !job.application_prompt_dismissed;
  useEffect(() => {
    if (
      askIfApplied &&
      document.activeElement === postingLink.current &&
      postingLink.current?.matches(':focus-visible')
    ) {
      applicationQuestion.current?.focus({ preventScroll: true });
    }
  }, [askIfApplied]);
  function recordPostingClick() {
    if (canConfirmApplication && !clickedPosting && !postingClick.isPending) {
      postingClick.mutate('open');
    }
  }
  const evidence = job.evidence.filter((item) => item.fact_ids.some((id) => factNames.has(id)));
  const needsReview = unacted && job.review_pending;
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
      {job.posting_status ? t('Application stage') : t('Job status')}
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
            {text(jobStatusLabel(status))}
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
        {t('Watch company')}
      </button>
      <button
        type="button"
        disabled={busy}
        aria-busy={pendingAction === 'avoid' || undefined}
        onClick={() => onCompanyAction(job, 'avoid')}
      >
        {t('Avoid company')}
      </button>
    </>
  );
  const assessment = (
    <>
      <JobFit job={job} />
      {job.previous_assessment && (
        <p className="field-help">
          {t(
            'This is the previous screening result. It may reflect earlier search preferences or posting details.',
          )}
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
                ? text(jobStatusLabel(pending.outcome))
                : pending.action === 'skip'
                  ? t('Skip this role?')
                  : t('Restore this role?')}
            </h2>
            <p>
              {t('{title} at {company}', {
                title: pending.job.title,
                company: pending.job.company,
              })}
            </p>
            <label>
              {pending.action === 'close' ? t('Stage at close') : t('Reason (optional)')}
              <select
                value={decisionValue}
                onChange={(event) => setDecisionValue(event.target.value)}
              >
                {pending.action === 'close' ? (
                  <>
                    <option value="">{t('Stage unknown')}</option>
                    {APPLICATION_STAGES.map((stage) => (
                      <option key={stage} value={stage}>
                        {t(stage)}
                      </option>
                    ))}
                  </>
                ) : (
                  <>
                    <option value="">{t('No reason')}</option>
                    {reasonOptions(pending.action === 'skip' ? skipReasons : restoreReasons, text)}
                  </>
                )}
              </select>
            </label>
            <div className="dialog-actions">
              <button type="button" className="quiet" onClick={closeDecision}>
                {t('Cancel')}
              </button>
              <button type="submit" disabled={busy}>
                {pending.action === 'close'
                  ? t('Save outcome')
                  : pending.action === 'skip'
                    ? t('Skip role')
                    : t('Restore to inbox')}
              </button>
            </div>
          </form>
        </WorkspaceDialog>
      )}
      <h2>{job.title}</h2>
      {applicationView && !locationSummarized ? (
        <div className="job-detail-meta">
          <JobDate job={job} />
        </div>
      ) : (
        <JobFacts job={job} />
      )}
      {job.screened_out && (
        <ScreeningDecision
          title={t('Screened out')}
          reason={job.reason}
          stage={job.screening_stage}
          evidence={job.evidence}
        />
      )}
      {original?.restored_from === 'skipped' && !job.has_live_source && (
        <p className="uncertain">
          {t(
            'Restored from your history. The current availability of this posting is unconfirmed.',
          )}
        </p>
      )}
      {original?.restored_from === 'skipped' && !job.has_current_assessment && (
        <p>{t('This posting has no saved assessment.')}</p>
      )}
      {original?.outcome && (
        <details className="posting">
          <summary>{t('Original screening before restore')}</summary>
          <ScreeningDecision
            title={original.outcome === 'needs_review' ? t('Screening notes') : t('Screened out')}
            reason={original.reason}
            stage={original.screening_stage}
            evidence={original.evidence}
          />
        </details>
      )}
      <div
        className="application-actions"
        data-inbox-review={canConfirmApplication || undefined}
        aria-label={t('Application actions')}
      >
        {applicationView && statusPicker}
        {canRestore && (
          <>
            <button
              disabled={busy}
              aria-busy={pendingAction === 'restore' || undefined}
              onClick={() => void onRestore('', job.id, job.version, job.status)}
            >
              {t('Restore to inbox')}
            </button>
            <button className="quiet" disabled={busy} onClick={() => prompt('restore')}>
              {t('Restore with reason')}
            </button>
          </>
        )}
        {inReview && !!job.alternate_postings?.length && (
          <label className="job-status-field">
            {t('Job posting')}
            <select
              className="control-picker"
              value={job.id}
              disabled={busy}
              onChange={(event) => onSelectPosting(event.target.value)}
            >
              <option value={job.id}>{t('{title} (selected)', { title: job.title })}</option>
              {job.alternate_postings.map((posting, index) => (
                <option key={posting.id} value={posting.id}>
                  {posting.title} (
                  {posting.location || t('alternate {number}', { number: index + 1 })})
                </option>
              ))}
            </select>
          </label>
        )}
        {job.posting_url && (
          <a
            ref={postingLink}
            className={
              canRestore || applicationView || clickedPosting ? 'button-link quiet' : 'button-link'
            }
            href={job.posting_url}
            target="_blank"
            rel="noreferrer"
            onClick={recordPostingClick}
            onAuxClick={(event) => {
              if (event.button === 1) recordPostingClick();
            }}
          >
            {t('View job post')} <WorkspaceIcon name="externalLink" />
            <span className="sr-only">{t(' (opens in a new tab)')}</span>
          </a>
        )}
        {inReview && (
          <>
            <button
              className={canConfirmApplication ? 'application-text-action' : 'quiet'}
              disabled={busy}
              aria-busy={pendingAction === 'skip' || undefined}
              onClick={() => prompt('skip')}
            >
              {t('Skip')}
            </button>
            {!askIfApplied && (
              <button
                className="quiet"
                disabled={busy}
                aria-busy={pendingAction === 'application' || undefined}
                onClick={() => onApplication(job, SUBMITTED)}
              >
                {t('Mark applied')}
              </button>
            )}
          </>
        )}
        {!inInbox && closingOutcome && (
          <button className="quiet" disabled={busy} onClick={() => promptOutcome(closingOutcome)}>
            {t('Edit closing stage')}
          </button>
        )}
        {applicationView && companyActions && (
          <Popup className="job-company-menu">
            <summary aria-label={t('Company actions for {company}', { company: job.company })}>
              {t('Company')} <WorkspaceIcon name="chevronDown" />
            </summary>
            <div className="popup-panel">{companyActions}</div>
          </Popup>
        )}
      </div>
      {askIfApplied && (
        <section
          className="application-confirmation"
          role="group"
          aria-labelledby={applicationQuestionId}
        >
          <h3 id={applicationQuestionId} ref={applicationQuestion} tabIndex={-1}>
            {t('Did you apply?')}
          </h3>
          <div className="application-confirmation-actions">
            <button
              disabled={busy || postingClick.isPending}
              aria-busy={pendingAction === 'application' || undefined}
              onClick={() => onApplication(job, SUBMITTED)}
            >
              {t('Yes')}
            </button>
            <button
              className="quiet"
              disabled={pendingAction === 'application' || postingClick.isPending}
              aria-busy={postingClick.isPending || undefined}
              onClick={(event) => {
                if (event.currentTarget.matches(':focus-visible')) postingLink.current?.focus();
                postingClick.mutate('dismiss');
              }}
            >
              {t('No')}
            </button>
          </div>
        </section>
      )}
      {postingClick.error && canConfirmApplication && (
        <div className="error" role="alert">
          <ApiErrorText message={postingClick.error.message} />
        </div>
      )}
      {!applicationView && !inInbox && !inReview && statusPicker}
      {!applicationView && companyActions && (
        <div
          className="company-actions"
          role="group"
          aria-label={t('Company actions for {company}', { company: job.company })}
        >
          {companyActions}
        </div>
      )}
      {actionFeedback}
      {nextAction && (
        <p className="job-activity">
          <strong>{t('Next action')}</strong> · {nextAction}
        </p>
      )}
      {!applicationView && assessment}
      {inReview &&
        original?.version !== job.version &&
        (roleLevel || (!needsReview && job.reason)) && (
          <section className="job-outcome">
            <h3>
              {job.outcome === 'needs_review' ? t('Screening notes') : t('Why this role matched')}
            </h3>
            {!needsReview && job.reason && <p>{job.reason}</p>}
            {roleLevel && (
              <>
                <p>
                  {t(ROLE_LEVEL_LABELS[roleLevel.level])} ·{' '}
                  {roleLevel.matches_target
                    ? t('Matches target level')
                    : t('Outside target levels')}
                </p>
                <blockquote>{roleLevel.quote}</blockquote>
              </>
            )}
          </section>
        )}
      {inReview && job.profile_question && (
        <div className="posting" role="group" aria-labelledby="profile-question">
          <strong id="profile-question">
            {t('Do you have experience with {experience}?', {
              experience: job.profile_question.experience,
            })}
          </strong>
          <p>{t('Your answer updates your profile.')}</p>
          <div className="profile-answer-actions">
            <button
              type="button"
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'yes' || undefined}
              onClick={() => onReview('yes')}
            >
              {t('Yes')}
            </button>
            <button
              type="button"
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'no' || undefined}
              onClick={() => onReview('no')}
            >
              {t('No')}
            </button>
          </div>
        </div>
      )}
      {unacted && job.review_question && (needsReview || job.previous_assessment) && (
        <div className="uncertain">
          <b>{t('Before applying')}</b>
          <p>{job.review_question}</p>
          {needsReview && (
            <button
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'accept' || undefined}
              onClick={() => onReview('accept')}
            >
              {t('Keep job')}
            </button>
          )}
        </div>
      )}
      {unacted && job.uncertainties.length > 0 && (
        <details className="posting">
          <summary>{t('Things to confirm')}</summary>
          {job.uncertainties.map((item, index) => (
            <p key={index}>{item}</p>
          ))}
        </details>
      )}
      {unacted && !job.screened_out && evidence.length > 0 && (
        <details className="posting">
          <summary>{t('Relevant experience')}</summary>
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
          <summary>{inInbox ? t('Location evidence') : t('Location and compensation')}</summary>
          <dl className="posting-facts">
            {(showFullLocation || locationSource) && (
              <>
                <dt>{applicationView ? t('Location') : t('Work location')}</dt>
                <dd>
                  {showFullLocation && (job.location || t('Location unclear'))}
                  {showFullLocation && locationSource && ' '}
                  {locationSource && (
                    <a
                      href={locationSource}
                      target="_blank"
                      rel="noreferrer"
                      aria-label={t('Work location source')}
                    >
                      {t('Source')}
                    </a>
                  )}
                </dd>
              </>
            )}
            {!inInbox && (
              <>
                <dt>{applicationView ? t('Published pay') : t('Published compensation')}</dt>
                <dd>{job.salary ?? t('Not disclosed')}</dd>
              </>
            )}
            {job.hq_evidence && (
              <>
                <dt>{t('Employer headquarters')}</dt>
                <dd>
                  {job.hq_evidence}
                  {job.hq_source && (
                    <>
                      {' '}
                      <a
                        href={job.hq_source}
                        target="_blank"
                        rel="noreferrer"
                        aria-label={t('Employer headquarters source')}
                      >
                        {t('Source')}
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
            {job.previous_assessment ? t('Previous screening') : t('Screening assessment')}
          </summary>
          {assessment}
          {job.reason && <p>{job.reason}</p>}
          {job.evidence.map((item, index) => (
            <EvidenceQuote key={index} evidence={item} />
          ))}
        </details>
      )}
      {job.description && (
        <details className="posting">
          <summary>{t('Full job description')}</summary>
          <p className="description">{job.description}</p>
        </details>
      )}
    </>
  );
}
