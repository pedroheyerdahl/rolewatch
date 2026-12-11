import { FirstSearch } from 'rolewatch-web';

type Status = Parameters<typeof FirstSearch>[0]['status'];

const status: Status = {
  matching: false,
  onboarding: { has_evidence: false, brief_saved: false, search_completed: false, hidden: false },
  index: { refreshed_at: '2026-12-11T05:40:00Z', next_refresh_after: '2026-12-11T17:00:00Z', open_jobs: 1_120_000, sources: 9800 },
  checking: { count: 0, delay: null, resumes_at: null },
  latest_pass: null,
  updated_at: null,
  new_since_visit: 0,
  inbox_revision: '0',
};
const ready = { ...status.onboarding, has_evidence: true, brief_saved: true };

function Frame({ status }: { status: Status }) {
  return (
    <div style={{ maxWidth: 760 }}>
      <FirstSearch status={status} busy={false} dismissing={false} onDismiss={() => {}} />
    </div>
  );
}

export function AddExperience() {
  return <Frame status={status} />;
}

export function ConfirmPreferences() {
  return <Frame status={{ ...status, onboarding: { ...status.onboarding, has_evidence: true } }} />;
}

export function FindingMatches() {
  return (
    <Frame
      status={{
        ...status,
        matching: true,
        onboarding: ready,
        checking: { count: 28, delay: null, resumes_at: null },
        latest_pass: { started_at: '2026-12-11T18:00:00Z', finished_at: null, total: 40, checked: 12, matches: 3 },
      }}
    />
  );
}

export function TakingLonger() {
  return (
    <Frame
      status={{
        ...status,
        onboarding: ready,
        latest_pass: { started_at: '2026-12-11T18:00:00Z', finished_at: '2026-12-11T18:20:00Z', total: 40, checked: 31, matches: 2 },
      }}
    />
  );
}
