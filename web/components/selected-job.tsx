import { useFormatLocale, useLocale, useT, useTranslateText } from './locale-provider';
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
import { ROLE_LEVEL_LABELS, type Evidence, type JobDetail, type Unknown } from '../lib/types';
import { EvidenceQuote } from './evidence-quote';
import { ErrorAlert, RetryAlert } from './workflow-feedback';
import { WorkspaceDialog } from './workspace-dialog';
import { MOBILE_WORKSPACE } from './workspace-sidebar';
import { WorkspaceSelect } from './workspace-select';
export type CompanyAction = 'watch' | 'avoid';
export type DecideJob = (job: JobDetail, action: 'skip' | 'restore', reason: string) => void;

/** Where a job stands in the review flow, from its status and screening outcome. */
function reviewState(job: JobDetail, inInbox: boolean) {
  const unacted = job.status === NOT_APPLIED;
  const inReview = unacted && !job.screened_out;
  return { unacted, inReview, canConfirmApplication: inInbox && inReview };
}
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

const unknownSettings: Record<string, keyof typeof jobMessages> = {
  blocked_employers: 'the employer',
  excluded_posting_languages: 'the posting language',
  employment_types: 'the employment type',
  salary_minimum: 'the pay',
  work_arrangements: 'the work arrangement',
  residence: 'where the role hires',
  authorized: 'the work authorization it needs',
  exclude_local_payroll: 'whether it hires through local payroll',
  employer_locations: 'where the employer is based',
};

const unknownCauses = {
  unstated: 'The posting does not say {settings}.',
  stated: 'The posting is unclear about {settings}.',
  disagreement: 'The posting and its sources disagree about {settings}.',
  not_run: 'Rolewatch did not check {settings}.',
  deferred: 'Rolewatch could not check {settings} within the AI spending limit.',
  read_failed: 'Rolewatch could not read {settings} from this posting.',
  no_reader: 'Rolewatch cannot read {settings} from this site.',
} as const;

/** One sentence for each reason screening could not decide a setting, naming the settings it affects. */
function useUnknownSentences(unknowns: Unknown[]) {
  const t = useT(jobMessages);
  const locale = useLocale();
  const settings = new Map<keyof typeof unknownCauses, Set<string>>();
  for (const unknown of unknowns) {
    const cause = unknown.disagreement ? 'disagreement' : (unknown.unread_cause ?? unknown.state);
    if (cause === 'unread' || !(unknown.criterion in unknownSettings)) continue;
    const names = settings.get(cause) ?? new Set<string>();
    names.add(t(unknownSettings[unknown.criterion]));
    settings.set(cause, names);
  }
  const list = new Intl.ListFormat(locale, { type: 'conjunction' });
  return [...settings].map(([cause, names]) =>
    t(unknownCauses[cause], { settings: list.format([...names]) }),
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
    board_facts: 'Job board details',
    application_facts: 'Application form',
    description_facts: 'Job description',
    research_facts: 'Employer research',
    fit: 'Fit assessment',
    // Saved with decisions screened before the funnel.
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
  onDecide: DecideJob;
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
  const canConfirmApplication = !!job && reviewState(job, inInbox).canConfirmApplication;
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
      {actionError && <ErrorAlert message={actionError} />}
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
              {canConfirmApplication && job.posting_clicked_at && (
                <span className="application-click-status">{t('Opened job post')}</span>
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
            busy={busy}
            pendingAction={pendingAction}
            actionFeedback={actionFeedback}
            onReview={(decision) => onReview(job, decision)}
            onApplication={onApplication}
            onSelectPosting={onSelectPosting}
            onDecide={onDecide}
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
  busy,
  pendingAction,
  actionFeedback,
  onReview,
  onDecide,
  onApplication,
  onSelectPosting,
  onCompanyAction,
}: {
  job: JobDetail;
  inInbox: boolean;
  applicationView: boolean;
  busy: boolean;
  pendingAction?: JobAction;
  actionFeedback: ReactNode;
  onReview: (decision: ReviewDecision) => void;
  onDecide: DecideJob;
  onApplication: UpdateApplication;
  onSelectPosting: (id: string) => void;
  onCompanyAction?: (job: JobDetail, action: CompanyAction) => void;
}) {
  const t = useT(jobMessages);
  const dateLocale = useFormatLocale();
  const text = useTranslateText(jobMessages);
  const { unacted, inReview, canConfirmApplication } = reviewState(job, inInbox);
  const [pending, setPending] = useState<PendingDecision | null>(null);
  const [decisionValue, setDecisionValue] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const postingLink = useRef<HTMLAnchorElement>(null);
  const applicationQuestion = useRef<HTMLHeadingElement>(null);
  const keyboardOpen = useRef(false);
  const applicationQuestionId = useId();
  const queryClient = useQueryClient();
  const postingClick = useMutation({
    mutationFn: async (action: 'open' | 'dismiss') => {
      try {
        await send(`jobs/${job.id}/posting-click`, 'PATCH', { action });
      } finally {
        await queryClient.invalidateQueries({ queryKey: ['job', job.id] });
      }
    },
  });
  const resetPostingClick = postingClick.reset;
  useEffect(() => {
    if (!canConfirmApplication) resetPostingClick();
  }, [canConfirmApplication, resetPostingClick]);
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
  const unknownSentences = useUnknownSentences(job.unknowns);
  const thingsToConfirm = [
    ...(job.may_be_closed === 'listing'
      ? [
          t(
            "This posting may be closed: the employer's daily job listing no longer shows it. Rolewatch is checking.",
          ),
        ]
      : []),
    ...(job.may_be_closed === 'board'
      ? [
          t(
            "This posting may be closed: Rolewatch hasn't been able to read the employer's job board for over two days.",
          ),
        ]
      : []),
    ...job.uncertainties,
    ...unknownSentences,
  ];
  const askIfApplied =
    canConfirmApplication && Boolean(job.posting_clicked_at) && !job.application_prompt_dismissed;
  useEffect(() => {
    if (askIfApplied && keyboardOpen.current) {
      keyboardOpen.current = false;
      if (
        document.activeElement === postingLink.current ||
        document.activeElement === document.body
      ) {
        applicationQuestion.current?.focus({ preventScroll: true });
      }
    }
  }, [askIfApplied]);
  function recordPostingClick(keyboard = false) {
    if (canConfirmApplication && !job.posting_clicked_at && !postingClick.isPending) {
      keyboardOpen.current = keyboard;
      postingClick.mutate('open');
    }
  }
  const evidence = job.evidence.filter((item) => item.fact_ids.some((id) => factNames.has(id)));
  const needsReview = unacted && job.review_pending;
  const canRestore = job.screened_out || job.status === SKIPPED;
  const restored = job.restored_screening;
  const original = restored && 'outcome' in restored ? restored : null;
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
    <WorkspaceSelect
      className="job-status-field"
      label={job.posting_status ? t('Application stage') : t('Job status')}
      value={job.status}
      disabled={busy}
      onChange={(status) => {
        if (isClosedApplication(status)) promptOutcome(status);
        else if (status === SKIPPED) prompt('skip');
        else if (job.status === SKIPPED && status === NOT_APPLIED) prompt('restore');
        else onApplication(job, status);
      }}
      options={statuses.map((value) => ({ value, label: text(jobStatusLabel(value)) }))}
    />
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
              else onDecide(openedJob, action, decisionValue);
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
            <WorkspaceSelect
              label={pending.action === 'close' ? t('Stage at close') : t('Reason (optional)')}
              value={decisionValue}
              onChange={setDecisionValue}
              options={
                pending.action === 'close'
                  ? [
                      { value: '', label: t('Stage unknown') },
                      ...APPLICATION_STAGES.map((value) => ({ value, label: t(value) })),
                    ]
                  : [
                      { value: '', label: t('No reason') },
                      ...Object.entries(
                        pending.action === 'skip' ? skipReasons : restoreReasons,
                      ).map(([value, label]) => ({ value, label: text(label) })),
                    ]
              }
            />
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
      {job.posting_closed_at && (
        <p className="uncertain">
          {t('The employer closed this posting on {date}.', {
            date: new Date(job.posting_closed_at).toLocaleDateString(dateLocale, {
              month: 'short',
              day: 'numeric',
              year: 'numeric',
            }),
          })}
        </p>
      )}
      {restored?.restored_from === 'skipped' && !job.has_live_source && (
        <p className="uncertain">
          {t(
            'Restored from your history. The current availability of this posting is unconfirmed.',
          )}
        </p>
      )}
      {restored?.restored_from === 'skipped' && !job.has_current_assessment && (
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
        data-confirming={askIfApplied || undefined}
        aria-label={t('Application actions')}
      >
        {applicationView && statusPicker}
        {canRestore && (
          <>
            <button
              disabled={busy}
              aria-busy={pendingAction === 'restore' || undefined}
              onClick={() => onDecide(job, 'restore', '')}
            >
              {t('Restore to inbox')}
            </button>
            <button className="quiet" disabled={busy} onClick={() => prompt('restore')}>
              {t('Restore with reason')}
            </button>
          </>
        )}
        {inReview && !!job.alternate_postings?.length && (
          <WorkspaceSelect
            className="job-status-field"
            label={t('Job posting')}
            value={job.id}
            disabled={busy}
            onChange={onSelectPosting}
            options={[
              { value: job.id, label: t('{title} (selected)', { title: job.title }) },
              ...job.alternate_postings.map((posting, index) => ({
                value: posting.id,
                label: `${posting.title} (${posting.location || t('alternate {number}', { number: index + 1 })})`,
              })),
            ]}
          />
        )}
        {job.posting_url && (
          <a
            ref={postingLink}
            className={
              canRestore || applicationView || askIfApplied ? 'button-link quiet' : 'button-link'
            }
            href={job.posting_url}
            target="_blank"
            rel="noreferrer"
            onClick={(event) => recordPostingClick(event.detail === 0)}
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
            <button
              className="quiet"
              disabled={busy}
              aria-busy={pendingAction === 'skip' || undefined}
              onClick={() => prompt('skip')}
            >
              {t('Skip')}
            </button>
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
        <ErrorAlert message={postingClick.error.message} />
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
      {unacted && thingsToConfirm.length > 0 && (
        <details className="posting">
          <summary>{t('Things to confirm')}</summary>
          {thingsToConfirm.map((item, index) => (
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
