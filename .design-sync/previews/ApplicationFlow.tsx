import { ApplicationFlow } from 'rolewatch-web';

// Outcome order matches application_stats.OUTCOMES.
const volume = Array.from({ length: 30 }, (_, i) => {
  const date = new Date(Date.UTC(2026, 10, 8 + i)).toISOString().slice(0, 10);
  return { date, count: [0, 2, 1, 0, 3, 1, 0, 0, 2, 4, 1, 0, 1, 2, 0, 0, 3, 1, 2, 0, 0, 1, 2, 1, 0, 0, 2, 1, 0, 1][i] };
});

const report = {
  applications: 32,
  undated: 0,
  interview_or_later: 7,
  offers: 1,
  outcomes: [
    { label: 'Active', count: 14 },
    { label: 'Rejected', count: 11 },
    { label: 'Declined', count: 2 },
    { label: 'Unknown', count: 5 },
  ],
  flow: [
    { stage: 'Submitted', counts: [8, 5, 0, 5] },
    { stage: 'Recruiter screen', counts: [3, 3, 1, 0] },
    { stage: 'Interview', counts: [2, 3, 1, 0] },
    { stage: 'Offer', counts: [1, 0, 0, 0] },
  ],
  volume,
};

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <div className="page-section stats-page" style={{ maxWidth: 820 }}>
      {children}
    </div>
  );
}

export function Last30Days() {
  return (
    <Frame>
      <ApplicationFlow report={report} />
    </Frame>
  );
}

export function NoApplications() {
  return (
    <Frame>
      <ApplicationFlow report={{ ...report, applications: 0, interview_or_later: 0, offers: 0, flow: [], volume: [] }} />
    </Frame>
  );
}
