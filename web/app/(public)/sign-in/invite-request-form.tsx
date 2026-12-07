'use client';

import { useT } from '../../../components/locale-provider';
import { publicMessages } from '../public-messages';
import { useActionState, useEffect, useRef, useState } from 'react';

import { trackLandingEvent } from '../../../components/landing-analytics';
import type { InviteRequestResult } from './entry-actions';

export function InviteRequestForm({
  action,
}: {
  action: (previous: InviteRequestResult, formData: FormData) => Promise<InviteRequestResult>;
}) {
  const t = useT(publicMessages);
  const [result, submit, pending] = useActionState(action, null);
  const [email, setEmail] = useState('');
  const confirmation = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    if (result && 'submitted' in result) trackLandingEvent('invite-request-submitted');
    confirmation.current?.focus();
  }, [result]);

  if (result && 'submitted' in result) {
    return (
      <p ref={confirmation} role="status" tabIndex={-1}>
        <strong>{t('Request received.')}</strong>{' '}
        {t('If we can offer you a spot, we’ll send an invite to your email.')}
      </p>
    );
  }

  return (
    <form action={submit} className="entry-form">
      <label>
        {t('Email address')}{' '}
        <input
          type="email"
          name="email"
          autoComplete="email"
          required
          maxLength={254}
          readOnly={pending}
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
      </label>
      {result && 'error' in result && (
        <p className="error" role="alert">
          {t(result.error)}
        </p>
      )}
      <button className="button-link" type="submit" disabled={pending}>
        {pending ? t('Submitting…') : t('Submit request')}
      </button>
    </form>
  );
}
