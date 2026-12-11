import { useEffect, useRef, type ReactNode } from 'react';
import { MatchingStatus } from 'rolewatch-web';

type Status = Parameters<typeof MatchingStatus>[0]['status'];

const status: Status = {
  matching: false,
  onboarding: { has_evidence: true, brief_saved: true, search_completed: true, hidden: true },
  index: { refreshed_at: '2026-12-11T17:40:00Z', next_refresh_after: '2026-12-12T05:00:00Z', open_jobs: 1_123_456, sources: 9876 },
  checking: { count: 0, delay: null, resumes_at: null },
  latest_pass: { started_at: '2026-12-11T17:45:00Z', finished_at: '2026-12-11T18:05:00Z', total: 2000, checked: 2000, matches: 14 },
  updated_at: '2026-12-11T18:05:00Z',
  new_since_visit: 3,
  inbox_revision: '4',
};

// MatchingStatus has no `open` prop, so open its <details> once the cell mounts.
function Opened({ children }: { children: ReactNode }) {
  const cell = useRef<HTMLDivElement>(null);
  useEffect(() => {
    cell.current?.querySelector('details')?.setAttribute('open', '');
  }, []);
  return (
    <div ref={cell} style={{ minHeight: 190, display: 'flex', justifyContent: 'flex-end', maxWidth: 520 }}>
      {children}
    </div>
  );
}

export function Updated() {
  return (
    <Opened>
      <MatchingStatus status={status} />
    </Opened>
  );
}

export function Checking() {
  return (
    <Opened>
      <MatchingStatus
        status={{ ...status, matching: true, new_since_visit: 0, checking: { count: 120, delay: null, resumes_at: null } }}
      />
    </Opened>
  );
}

export function DailyLimit() {
  return (
    <Opened>
      <MatchingStatus status={{ ...status, checking: { count: 120, delay: 'limit', resumes_at: '2026-12-12T00:00:00Z' } }} />
    </Opened>
  );
}
