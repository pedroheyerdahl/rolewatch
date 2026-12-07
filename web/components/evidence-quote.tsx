import { useT } from './locale-provider';
import { jobMessages } from '../lib/job-messages';
import type { Evidence } from '../lib/types';

export function EvidenceQuote({ evidence }: { evidence: Evidence }) {
  const t = useT(jobMessages);
  return (
    <blockquote>
      {evidence.quote}
      {evidence.source_url && (
        <>
          {' '}
          <a href={evidence.source_url} target="_blank" rel="noreferrer">
            {t('Source')}
          </a>
        </>
      )}
    </blockquote>
  );
}
