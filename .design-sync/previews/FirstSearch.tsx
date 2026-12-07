import { FirstSearch } from 'rolewatch-web';

const status = { has_evidence: false, brief_saved: false, search_completed: false, hidden: false };

function Frame({ children }: { children: React.ReactNode }) {
  return <div style={{ maxWidth: 760 }}>{children}</div>;
}

export function AddExperience() {
  return (
    <Frame>
      <FirstSearch status={status} busy={false} onRun={() => {}} onDismiss={() => {}} />
    </Frame>
  );
}

export function ConfirmPreferences() {
  return (
    <Frame>
      <FirstSearch status={{ ...status, has_evidence: true }} busy={false} onRun={() => {}} onDismiss={() => {}} />
    </Frame>
  );
}

export function ReadyToRun() {
  return (
    <Frame>
      <FirstSearch status={{ ...status, has_evidence: true, brief_saved: true }} busy={false} onRun={() => {}} onDismiss={() => {}} />
    </Frame>
  );
}

export function Running() {
  return (
    <Frame>
      <FirstSearch status={{ ...status, has_evidence: true, brief_saved: true }} phase="screening" busy={false} onRun={() => {}} onDismiss={() => {}} />
    </Frame>
  );
}

export function FailedRetry() {
  return (
    <Frame>
      <FirstSearch status={{ ...status, has_evidence: true, brief_saved: true }} phase="error" busy={false} onRun={() => {}} onDismiss={() => {}} />
    </Frame>
  );
}
