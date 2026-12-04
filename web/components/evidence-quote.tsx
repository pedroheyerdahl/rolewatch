import type { Evidence } from '../lib/types';

export function EvidenceQuote({ evidence }: { evidence: Evidence }) {
  return (
    <blockquote>
      {evidence.quote}
      {evidence.source_url && (
        <>
          {' '}
          <a href={evidence.source_url} target="_blank" rel="noreferrer">
            Source
          </a>
        </>
      )}
    </blockquote>
  );
}
