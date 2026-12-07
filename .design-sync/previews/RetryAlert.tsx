import { RetryAlert } from 'rolewatch-web';

export function LoadFailed() {
  return (
    <div style={{ maxWidth: 560 }}>
      <RetryAlert error="Could not load this job. Check your connection and try again." onRetry={() => {}} />
    </div>
  );
}

export function RefreshLabel() {
  return (
    <div style={{ maxWidth: 560 }}>
      <RetryAlert error="Search history is out of date." label="Refresh" onRetry={() => {}} />
    </div>
  );
}

export function LongMessage() {
  return (
    <div style={{ maxWidth: 420 }}>
      <RetryAlert
        error="Rolewatch could not read your search preferences. Your saved targets and locations are unchanged."
        onRetry={() => {}}
      />
    </div>
  );
}
