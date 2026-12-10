'use client';

import {
  createContext,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from 'react';
import { submitProductFeedback } from '../app/product-feedback-action';
import { betaNoticeCookie } from '../lib/browser-preferences';
import { feedbackFailures, feedbackMessages } from '../lib/feedback-messages';
import { useT } from './locale-provider';
import { WorkspaceIcon } from './workspace-icon';

const BetaDismissed = createContext(false);

export function BetaFeedback({
  initiallyDismissed,
  inviteOnly,
  showBanner,
  children,
}: {
  initiallyDismissed: boolean;
  inviteOnly: boolean;
  showBanner: boolean;
  children: ReactNode;
}) {
  const [dismissed, setDismissed] = useState(initiallyDismissed);
  const t = useT(feedbackMessages);

  function dismiss() {
    setDismissed(true);
    try {
      document.cookie = `${betaNoticeCookie}=1; Path=/; Max-Age=31536000; SameSite=Lax`;
    } catch {
      // Dismiss for this visit when the browser blocks cookies.
    }
    document.querySelector('main')?.focus({ preventScroll: true });
  }

  return (
    <BetaDismissed value={dismissed}>
      {!dismissed && showBanner && (
        <FeedbackForm
          banner={{
            label: inviteOnly ? t('Beta') : t('Public beta'),
            notice: inviteOnly ? t('Rolewatch is in beta.') : t('Rolewatch is in public beta.'),
            dismiss,
          }}
        />
      )}
      {children}
    </BetaDismissed>
  );
}

export function InboxFeedback() {
  return useContext(BetaDismissed) ? <FeedbackForm /> : null;
}

export function FeedbackForm({
  banner,
}: {
  banner?: { label: string; notice: string; dismiss: () => void };
}) {
  const t = useT(feedbackMessages);
  const formId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const submission = useRef<{ id: string; message: string } | null>(null);
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState('');
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<Awaited<ReturnType<typeof submitProductFeedback>>>();
  const sent = result === 'sent';

  useEffect(() => {
    if (open) input.current?.focus();
  }, [open]);

  function closeForm() {
    setOpen(false);
    setMessage('');
    setResult(undefined);
    submission.current = null;
    trigger.current?.focus();
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const note = message.trim();
    if (!note || pending) return;
    setPending(true);
    setResult(undefined);
    try {
      if (submission.current?.message !== note) {
        submission.current = { id: crypto.randomUUID(), message: note };
      }
      const response = await submitProductFeedback(submission.current.id, note);
      if (response === 'sent') closeForm();
      setResult(response);
    } catch {
      setResult('failed');
    } finally {
      setPending(false);
    }
  }

  const Container = banner ? 'aside' : 'div';
  return (
    <Container
      className={banner ? 'beta-feedback-banner' : 'beta-feedback-inbox'}
      aria-label={banner?.label}
    >
      <div className="beta-feedback-inner">
        <div className="beta-feedback-row">
          {banner && (
            <p>
              {banner.notice}{' '}
              {t(
                'Thanks for giving it a try. If something isn’t working as expected, we’d appreciate a quick note.',
              )}
            </p>
          )}
          <button
            ref={trigger}
            type="button"
            className={banner ? 'beta-feedback-trigger quiet' : 'beta-feedback-trigger'}
            aria-expanded={open}
            aria-controls={formId}
            onClick={() => {
              if (pending) return;
              if (sent) setResult(undefined);
              setOpen(!open);
            }}
          >
            {t('Send feedback')}
          </button>
          {banner && (
            <button
              type="button"
              className="beta-feedback-dismiss"
              aria-label={t('Dismiss beta notice')}
              disabled={pending}
              onClick={banner.dismiss}
            >
              <WorkspaceIcon name="close" />
            </button>
          )}
        </div>
        <div id={formId}>
          {open && (
            <form className="beta-feedback-form" onSubmit={submit}>
              <label htmlFor={`${formId}-message`}>
                {t('What went wrong, or what could work better?')}
              </label>
              <textarea
                ref={input}
                id={`${formId}-message`}
                name="message"
                rows={3}
                maxLength={2000}
                required
                value={message}
                readOnly={pending}
                onChange={(event) => setMessage(event.target.value)}
              />
              {result && !sent && <p role="alert">{t(feedbackFailures[result])}</p>}
              <div className="beta-feedback-actions">
                <button
                  type="submit"
                  disabled={pending || !message.trim()}
                  aria-busy={pending || undefined}
                >
                  {pending ? t('Sending…') : t('Send')}
                </button>
                <button type="button" className="quiet" disabled={pending} onClick={closeForm}>
                  {t('Cancel')}
                </button>
              </div>
            </form>
          )}
        </div>
        <p
          className={sent ? 'beta-feedback-success' : 'sr-only'}
          aria-live="polite"
          role={sent ? 'status' : undefined}
        >
          {sent && t('Thanks, we got your feedback.')}
        </p>
      </div>
    </Container>
  );
}
