import { useT } from './locale-provider';
import { apiMessages } from '../lib/api-messages';
import { settingsMessages } from '../lib/settings-messages';
import type { ReactNode } from 'react';
import { WorkspaceIcon } from './workspace-icon';

export function ApiErrorText({ message }: { message: string }) {
  const t = useT(apiMessages);
  return t(message);
}

export function RetryAlert({
  error,
  onRetry,
  label,
}: {
  error: string;
  onRetry: () => void;
  label?: string;
}) {
  const t = useT(settingsMessages);
  return (
    <div className="error" role="alert">
      <span>
        <ApiErrorText message={error} />
      </span>
      <button type="button" className="quiet" onClick={onRetry}>
        {label ?? t('Retry')}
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
