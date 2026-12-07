import { JobDate } from 'rolewatch-web';

const job = {
  id: 'j1',
  title: 'Senior Product Designer, Growth',
  company: 'Northwind Health',
  location: 'Remote · Brazil',
  salary: null,
  previous_assessment: false,
  outcome: 'match',
  reason: '',
  status: 'Not applied yet',
  posting_status: null,
  fit: { role: 'target', requirements: 'met', location: 'eligible', pay: 'unknown' },
  closed_at_stage: null,
  review_pending: false,
  status_changed_at: null,
  screened_out: false,
  restored: false,
  screening_stage: null,
  posted_at: '2026-11-28T09:00:00Z',
  found_at: '2026-11-29T09:00:00Z',
  next_action: null,
} as const;

// Mirrors the application-view detail pane, where JobDate sits under the title.
function Meta({ children }: { children: React.ReactNode }) {
  return (
    <div className="workspace" data-detail-open="" style={{ display: 'block', height: 'auto', maxWidth: 520 }}>
      <aside className="job-detail" aria-label="Job details">
        <div className="job-detail-content">
          <h2>{job.title}</h2>
          <div className="job-detail-meta">{children}</div>
        </div>
      </aside>
    </div>
  );
}

export function Posted() {
  return <Meta><JobDate job={job} /></Meta>;
}

export function Found() {
  return <Meta><JobDate job={{ ...job, posted_at: null }} /></Meta>;
}

export function StatusUpdated() {
  return <Meta><JobDate job={{ ...job, status: 'Interviewing', status_changed_at: '2026-12-02T14:00:00Z' }} /></Meta>;
}

export function CompactLastYear() {
  return <Meta><JobDate job={{ ...job, posted_at: '2025-12-18T09:00:00Z' }} compact /></Meta>;
}
