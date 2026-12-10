import { useLocale, useT } from './locale-provider';
import { translate } from '../lib/locale';
import { apiMessages } from '../lib/api-messages';
import { settingsMessages } from '../lib/settings-messages';
import type { ReactNode } from 'react';
import { WorkspaceIcon } from './workspace-icon';

/** API errors are known only at runtime, so an unlisted one stays in English. */
export function ApiErrorText({ message }: { message: string }) {
  return translate(useLocale(), apiMessages, message);
}

export function ErrorAlert({ message, id }: { message: string; id?: string }) {
  return (
    <div id={id} className="error" role="alert">
      <ApiErrorText message={message} />
    </div>
  );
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
