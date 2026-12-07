import { JobCard } from 'rolewatch-web';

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

const jobs = [
  { ...base, id: 'j1', title: 'Senior Product Designer, Growth', company: 'Northwind Health', location: 'Remote · Brazil', salary: 'R$ 22,000–28,000 / month' },
  { ...base, id: 'j2', title: 'Staff Frontend Engineer', company: 'Lumen Freight', location: 'Hybrid · Lisbon, Portugal', salary: null, review_pending: true },
  { ...base, id: 'j3', title: 'Engineering Manager, Payments', company: 'Tidewater Bank', location: 'Remote · Americas / Europe / Africa', salary: 'US$ 180,000–210,000 / year' },
];

function Heading({ applicationView = false }) {
  return (
    <div className="job-list-heading" aria-hidden="true">
      <span>Role</span>
      <span>{applicationView ? 'Stage' : 'Location'}</span>
      <span>{applicationView ? 'Activity' : 'Published pay'}</span>
    </div>
  );
}

export function InboxList() {
  return (
    <div className="workspace" style={{ display: 'block', maxWidth: 720 }}>
      <section className="jobs-list" aria-label="Inbox">
        <Heading />
        {jobs.map((job, i) => (
          <JobCard key={job.id} job={job} selected={i === 0} applicationView={false} onOpen={() => {}} />
        ))}
      </section>
    </div>
  );
}

export function Applications() {
  const applied: Array<Parameters<typeof JobCard>[0]['job']> = [
    { ...jobs[0], status: 'Interviewing', status_changed_at: '2026-12-02T14:00:00Z', next_action: 'Portfolio review on Dec 9' },
    { ...jobs[1], status: 'Submitted', status_changed_at: '2026-11-30T10:00:00Z' },
    { ...jobs[2], status: 'Rejected', closed_at_stage: 'Recruiter screen', status_changed_at: '2026-11-20T10:00:00Z' },
  ];
  return (
    <div className="workspace" data-application-view="" style={{ display: 'block', maxWidth: 720 }}>
      <section className="jobs-list" aria-label="Applications">
        <Heading applicationView />
        {applied.map((job) => (
          <JobCard key={job.id} job={job} selected={false} applicationView onOpen={() => {}} />
        ))}
      </section>
    </div>
  );
}

export function ScreenedOut() {
  const job = { ...jobs[2], id: 'j4', screened_out: true, reason: 'The posting requires on-site work in Toronto, and your residence is Brazil.' };
  return (
    <div className="workspace" style={{ display: 'block', maxWidth: 720 }}>
      <section className="jobs-list" aria-label="Screened out">
        <JobCard job={job} selected={false} applicationView={false} onOpen={() => {}} />
      </section>
    </div>
  );
}
