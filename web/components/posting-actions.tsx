import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useId, useRef, type ReactNode } from 'react';
import { send } from '../lib/api-client';
import { jobMessages } from '../lib/job-messages';
import type { JobDetail } from '../lib/types';
import { useT } from './locale-provider';
import { WorkspaceIcon } from './workspace-icon';
import { WorkspaceSelect } from './workspace-select';
import { ErrorAlert } from './workflow-feedback';

export function PostingActions({
  job,
  inReview,
  canConfirmApplication,
  quietLink,
  busy,
  submitting,
  onMarkApplied,
  onSelectPosting,
  beforePosting,
  children,
}: {
  job: JobDetail;
  inReview: boolean;
  canConfirmApplication: boolean;
  quietLink: boolean;
  busy: boolean;
  submitting: boolean;
  onMarkApplied: () => void;
  onSelectPosting: (id: string) => void;
  beforePosting: ReactNode;
  children: ReactNode;
}) {
  const t = useT(jobMessages);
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
  return (
    <>
      <div
        className="application-actions"
        data-confirming={askIfApplied || undefined}
        aria-label={t('Application actions')}
      >
        {beforePosting}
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
            className={quietLink || askIfApplied ? 'button-link quiet' : 'button-link'}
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
        {inReview && !askIfApplied && (
          <button
            className="quiet"
            disabled={busy}
            aria-busy={submitting || undefined}
            onClick={onMarkApplied}
          >
            {t('Mark applied')}
          </button>
        )}
        {children}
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
              aria-busy={submitting || undefined}
              onClick={onMarkApplied}
            >
              {t('Yes')}
            </button>
            <button
              className="quiet"
              disabled={submitting || postingClick.isPending}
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
    </>
  );
}
