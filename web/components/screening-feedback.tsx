import { useQuery } from '@tanstack/react-query';
import { apiQuery } from '../lib/api-client';
import { EvidenceQuote } from './evidence-quote';
import { pluralize } from '../lib/pluralize';
import { RetryAlert } from './workflow-feedback';
import { restoreReasons, skipReasons } from '../lib/screening-reasons';
import type { FeedbackEntry } from '../lib/types';

const reasonLabels: Record<string, string> = { ...skipReasons, ...restoreReasons };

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
        <section className="screening-decision" key={entry.id}>
          <strong>
            {entry.title} · {entry.company}
          </strong>
          <p>
            {entry.action === 'skip'
              ? 'Skipped'
              : entry.source === 'screened'
                ? 'Restored screened role'
                : 'Restored skipped role'}{' '}
            · {reasonLabels[entry.reason] || entry.reason}
          </p>
          {entry.evidence.reason && <p>Decision evidence: {entry.evidence.reason}</p>}
          {entry.evidence.evidence?.map((item, index) => (
            <EvidenceQuote key={index} evidence={item} />
          ))}
        </section>
      ))}
    </div>
  );
}
