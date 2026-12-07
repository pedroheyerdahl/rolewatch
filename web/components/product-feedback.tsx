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
import type { LandingLocale } from '../lib/public-site';
import { WorkspaceIcon } from './workspace-icon';

const copy = {
  en: {
    beta: 'Beta',
    publicBeta: 'Public beta',
    betaNotice: 'Rolewatch is in beta.',
    publicBetaNotice: 'Rolewatch is in public beta.',
    notice:
      'Thanks for giving it a try. If something isn’t working as expected, we’d appreciate a quick note.',
    feedback: 'Send feedback',
    dismiss: 'Dismiss beta notice',
    prompt: 'What went wrong, or what could work better?',
    send: 'Send',
    sending: 'Sending…',
    cancel: 'Cancel',
    sent: 'Thanks, we got your feedback.',
    invalid: 'Enter a message of up to 2,000 characters.',
    limited: 'You’ve sent several messages. Please try again later.',
    failed: 'We couldn’t send your feedback. Try again.',
  },
  'pt-BR': {
    beta: 'Beta',
    publicBeta: 'Beta público',
    betaNotice: 'O Rolewatch está em beta.',
    publicBetaNotice: 'O Rolewatch está em beta público.',
    notice: 'Obrigado por testar. Se algo não funcionar como esperado, conte pra gente.',
    feedback: 'Enviar feedback',
    dismiss: 'Fechar aviso do beta',
    prompt: 'O que deu errado ou poderia funcionar melhor?',
    send: 'Enviar',
    sending: 'Enviando…',
    cancel: 'Cancelar',
    sent: 'Obrigado, recebemos seu feedback.',
    invalid: 'Escreva uma mensagem de até 2.000 caracteres.',
    limited: 'Você já enviou várias mensagens. Tente novamente mais tarde.',
    failed: 'Não foi possível enviar seu feedback. Tente novamente.',
  },
  es: {
    beta: 'Beta',
    publicBeta: 'Beta pública',
    betaNotice: 'Rolewatch está en beta.',
    publicBetaNotice: 'Rolewatch está en beta pública.',
    notice: 'Gracias por probarlo. Si algo no funciona como esperabas, cuéntanos.',
    feedback: 'Enviar comentarios',
    dismiss: 'Cerrar aviso de la beta',
    prompt: '¿Qué falló o qué podría funcionar mejor?',
    send: 'Enviar',
    sending: 'Enviando…',
    cancel: 'Cancelar',
    sent: 'Gracias, recibimos tus comentarios.',
    invalid: 'Escribe un mensaje de hasta 2.000 caracteres.',
    limited: 'Ya enviaste varios mensajes. Inténtalo de nuevo más tarde.',
    failed: 'No pudimos enviar tus comentarios. Inténtalo de nuevo.',
  },
} satisfies Record<LandingLocale, Record<string, string>>;

const BetaDismissed = createContext(false);

export function BetaFeedback({
  initiallyDismissed,
  inviteOnly,
  locale,
  children,
}: {
  initiallyDismissed: boolean;
  inviteOnly: boolean;
  locale: LandingLocale;
  children: ReactNode;
}) {
  const [dismissed, setDismissed] = useState(initiallyDismissed);
  const labels = copy[locale];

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
      {!dismissed && (
        <FeedbackForm
          locale={locale}
          banner={{
            label: inviteOnly ? labels.beta : labels.publicBeta,
            notice: inviteOnly ? labels.betaNotice : labels.publicBetaNotice,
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

function FeedbackForm({
  locale = 'en',
  banner,
}: {
  locale?: LandingLocale;
  banner?: { label: string; notice: string; dismiss: () => void };
}) {
  const labels = copy[locale];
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
              {banner.notice} {labels.notice}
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
            {labels.feedback}
          </button>
          {banner && (
            <button
              type="button"
              className="beta-feedback-dismiss"
              aria-label={labels.dismiss}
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
              <label htmlFor={`${formId}-message`}>{labels.prompt}</label>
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
              {result && !sent && <p role="alert">{labels[result]}</p>}
              <div className="beta-feedback-actions">
                <button
                  type="submit"
                  disabled={pending || !message.trim()}
                  aria-busy={pending || undefined}
                >
                  {pending ? labels.sending : labels.send}
                </button>
                <button type="button" className="quiet" disabled={pending} onClick={closeForm}>
                  {labels.cancel}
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
          {sent && labels.sent}
        </p>
      </div>
    </Container>
  );
}
