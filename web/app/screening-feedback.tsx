import { useQuery } from '@tanstack/react-query';
import { apiQuery } from './api-client';
import { restoreReasons, skipReasons } from './screening-reasons';
import type { FeedbackEntry } from './types';

const reasonLabels: Record<string, string> = { ...skipReasons, ...restoreReasons };

export function ScreeningFeedback() {
  const { data, error, refetch } = useQuery(
    apiQuery<{ entries: FeedbackEntry[] }>('screening-feedback'),
  );
  const entries = data?.entries;
  if (error)
    return (
      <div className="error" role="alert">
        {error.message}
        <button type="button" className="quiet" onClick={() => void refetch()}>
          Retry
        </button>
      </div>
    );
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
        {entries.length} recorded {entries.length === 1 ? 'reason' : 'reasons'}.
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
            <blockquote key={index}>
              {item.quote}
              {item.source_url && (
                <>
                  {' '}
                  <a href={item.source_url} target="_blank" rel="noreferrer">
                    Source
                  </a>
                </>
              )}
            </blockquote>
          ))}
        </section>
      ))}
    </div>
  );
}
