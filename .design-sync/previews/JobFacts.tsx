import { JobFacts } from 'rolewatch-web';

type Job = Parameters<typeof JobFacts>[0]['job'];

const base = {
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

function Detail({ children }: { children: React.ReactNode }) {
  return (
    <div className="workspace" data-detail-open="" style={{ display: 'block', height: 'auto', maxWidth: 520 }}>
      <aside className="job-detail" aria-label="Job details">
        <div className="job-detail-content">{children}</div>
      </aside>
    </div>
  );
}

export function PublishedPay() {
  const job = { ...base, id: 'j1', title: 'Senior Product Designer, Growth', company: 'Northwind Health', location: 'Remote · Brazil', salary: 'R$ 22,000–28,000 / month' };
  return <Detail><h2>{job.title}</h2><JobFacts job={job} /></Detail>;
}

export function PayNotDisclosed() {
  const job: Job = { ...base, id: 'j2', title: 'Staff Frontend Engineer', company: 'Lumen Freight', location: 'Hybrid · Lisbon, Portugal', salary: null, fit: { ...base.fit, pay: 'unknown' } };
  return <Detail><h2>{job.title}</h2><JobFacts job={job} /></Detail>;
}

export function WithoutDate() {
  const job: Job = { ...base, id: 'j3', title: 'Engineering Manager, Payments', company: 'Tidewater Bank', location: 'Remote · Americas / Europe / Africa', salary: 'US$ 180,000–210,000 / year', status: 'Interviewing', status_changed_at: '2026-12-02T14:00:00Z' };
  return <Detail><h2>{job.title}</h2><JobFacts job={job} showDate={false} /></Detail>;
}
