'use client';

import { useQuery } from '@tanstack/react-query';
import { apiQuery } from '../lib/api-client';
import { EvidenceQuote } from './evidence-quote';
import { pluralize } from '../lib/pluralize';
import { RetryAlert } from './workflow-feedback';
import { screeningReasonLabel } from '../lib/screening-reasons';
import type { FeedbackEntry } from '../lib/types';

export function ScreeningFeedback() {
  const { data, error, refetch } = useQuery(
    apiQuery<{ entries: FeedbackEntry[] }>('screening-feedback'),
  );
  const entries = data?.entries;
  if (error) return <RetryAlert error={error.message} onRetry={() => void refetch()} />;
  if (!entries) return <p role="status">Loading feedback…</p>;
  if (!entries.length)
    return (
      <p>
        No reasons added yet. Reasons you add when skipping or restoring a role will appear here.
      </p>
    );
  return (
    <div className="feedback-summary">
      <p>
        {entries.length} recorded {pluralize(entries.length, 'reason')}.
      </p>
      {entries.map((entry) => (
        <section className="feedback-entry" key={entry.id}>
          <p className="feedback-reason">
            {entry.action === 'skip'
              ? 'Skipped'
              : entry.source === 'screened'
                ? 'Restored screened role'
                : 'Restored skipped role'}{' '}
            · {screeningReasonLabel(entry.reason)}
          </p>
          <div className="feedback-entry-heading">
            <h2>{entry.title}</h2>
            <span>{entry.company}</span>
          </div>
          {(entry.evidence.reason || !!entry.evidence.evidence?.length) && (
            <details className="feedback-evidence">
              <summary>Decision evidence</summary>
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
