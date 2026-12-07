import { StatusBadge } from 'rolewatch-web';

const base = {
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
  fit: { role: 'target', requirements: 'met', location: 'eligible', pay: 'at_or_above_minimum' },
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

const row = { display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' } as const;

export function Inbox() {
  return (
    <div style={row}>
      <StatusBadge job={{ ...base, review_pending: true }} />
      <StatusBadge job={{ ...base, restored: true }} />
      <StatusBadge job={{ ...base, screened_out: true }} />
      <StatusBadge job={{ ...base, status: 'Decided not to apply' }} />
    </div>
  );
}

export function ApplicationStages() {
  return (
    <div style={row}>
      <StatusBadge job={{ ...base, status: 'Submitted' }} />
      <StatusBadge job={{ ...base, status: 'Recruiter screen' }} />
      <StatusBadge job={{ ...base, status: 'Interviewing' }} />
      <StatusBadge job={{ ...base, status: 'Final interview' }} />
      <StatusBadge job={{ ...base, status: 'Offer' }} />
    </div>
  );
}

export function Closed() {
  return (
    <div style={row}>
      <StatusBadge job={{ ...base, status: 'Rejected', closed_at_stage: 'Recruiter screen' }} />
      <StatusBadge job={{ ...base, status: 'Declined', closed_at_stage: 'Offer' }} />
      <StatusBadge job={{ ...base, status: 'Rejected' }} />
    </div>
  );
}

export function PostingClosed() {
  return (
    <div style={row}>
      <StatusBadge job={{ ...base, status: 'Submitted', posting_status: 'Closed' }} />
      <StatusBadge job={{ ...base, status: 'Interviewing', posting_status: 'Posting closed' }} />
    </div>
  );
}
