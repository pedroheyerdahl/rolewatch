'use client';

import { useT, useTranslateText } from './locale-provider';
import { jobMessages } from '../lib/job-messages';

import { useQuery } from '@tanstack/react-query';
import { apiQuery } from '../lib/api-client';
import { EvidenceQuote } from './evidence-quote';
import { RetryAlert } from './workflow-feedback';
import { screeningReasonLabel } from '../lib/screening-reasons';
import type { FeedbackEntry } from '../lib/types';

export function ScreeningFeedback() {
  const t = useT(jobMessages);
  const text = useTranslateText(jobMessages);
  const { data, error, refetch } = useQuery(
    apiQuery<{ entries: FeedbackEntry[] }>('screening-feedback'),
  );
  const entries = data?.entries;
  if (error) return <RetryAlert error={error.message} onRetry={() => void refetch()} />;
  if (!entries) return <p role="status">{t('Loading feedback…')}</p>;
  if (!entries.length)
    return (
      <p>
        {t(
          'No reasons added yet. Reasons you add when skipping or restoring a role will appear here.',
        )}
      </p>
    );
  return (
    <div className="feedback-summary">
      <p>
        {t(entries.length === 1 ? '{count} recorded reason.' : '{count} recorded reasons.', {
          count: entries.length,
        })}
      </p>
      {entries.map((entry) => (
        <section className="feedback-entry" key={entry.id}>
          <p className="feedback-reason">
            {entry.action === 'skip'
              ? t('Skipped')
              : entry.source === 'screened'
                ? t('Restored screened role')
                : t('Restored skipped role')}{' '}
            · {text(screeningReasonLabel(entry.reason))}
          </p>
          <div className="feedback-entry-heading">
            <h2>{entry.title}</h2>
            <span>{entry.company}</span>
          </div>
          {(entry.evidence.reason || !!entry.evidence.evidence?.length) && (
            <details className="feedback-evidence">
              <summary>{t('Decision evidence')}</summary>
              {entry.evidence.reason && <p>{entry.evidence.reason}</p>}
              {entry.evidence.evidence?.map((item, index) => (
                <EvidenceQuote key={index} evidence={item} />
              ))}
            </details>
          )}
        </section>
      ))}
    </div>
  );
}
