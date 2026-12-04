import type { ReactNode } from 'react';
import { WorkspaceIcon } from './workspace-icon';

export function RetryAlert({
  error,
  onRetry,
  label = 'Retry',
}: {
  error: string;
  onRetry: () => void;
  label?: string;
}) {
  return (
    <div className="error" role="alert">
      <span>{error}</span>
      <button type="button" className="quiet" onClick={onRetry}>
        {label}
      </button>
    </div>
  );
}

export function FeedbackCheck() {
  return (
    <span className="feedback-check">
      <WorkspaceIcon name="check" />
    </span>
  );
}

export function SavedNotice({ children }: { children: ReactNode }) {
  return (
    <p className="notice save-feedback" role="status">
      <FeedbackCheck />
      {children}
    </p>
  );
}
