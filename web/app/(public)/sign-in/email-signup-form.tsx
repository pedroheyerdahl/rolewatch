'use client';

import { useT } from '../../../components/locale-provider';
import { publicMessages } from '../public-messages';
import { useActionState } from 'react';
import type { SignupResult, VerificationResult } from './entry-actions';

export function EmailSignupForm({
  action,
}: {
  action: (previous: SignupResult, data: FormData) => Promise<SignupResult>;
}) {
  const t = useT(publicMessages);
  const [result, submit, pending] = useActionState(action, null);

  return (
    <form action={submit} className="entry-form signup-form">
      <div className="signup-name">
        <label>
          {t('First name')}
          <input
            name="firstName"
            autoComplete="given-name"
            required
            maxLength={100}
            defaultValue={result?.fields.firstName}
          />
        </label>
        <label>
          {t('Last name')}
          <input
            name="lastName"
            autoComplete="family-name"
            required
            maxLength={100}
            defaultValue={result?.fields.lastName}
          />
        </label>
      </div>
      <label>
        {t('Email address')}
        <input
          name="email"
          type="email"
          autoComplete="email"
          required
          maxLength={254}
          defaultValue={result?.fields.email}
        />
      </label>
      <label>
        {t('Password')}
        <input
          name="password"
          type="password"
          autoComplete="new-password"
          required
          maxLength={1024}
        />
      </label>
      <label>
        {t('Confirm password')}
        <input
          name="confirmPassword"
          type="password"
          autoComplete="new-password"
          required
          maxLength={1024}
        />
      </label>
      {result && (
        <p className="error" role="alert">
          {t(result.error)}
        </p>
      )}
      <button className="button-link" type="submit" disabled={pending}>
        {pending ? t('Creating account…') : t('Create account')}
      </button>
    </form>
  );
}

export function EmailVerificationForm({
  action,
}: {
  action: (previous: VerificationResult, data: FormData) => Promise<VerificationResult>;
}) {
  const t = useT(publicMessages);
  const [result, submit, pending] = useActionState(action, null);

  return (
    <form action={submit} className="entry-form signup-form">
      <label>
        {t('Verification code')}
        <input
          name="code"
          inputMode="numeric"
          autoComplete="one-time-code"
          pattern="[0-9]{6}"
          maxLength={6}
          required
        />
      </label>
      {result &&
        ('error' in result ? (
          <p className="error" role="alert">
            {t(result.error)}
          </p>
        ) : (
          <p role="status">{t('We sent a new code.')}</p>
        ))}
      <button className="button-link" type="submit" disabled={pending}>
        {t('Verify email')}
      </button>
      <button
        className="button-link quiet"
        type="submit"
        name="operation"
        value="resend"
        formNoValidate
        disabled={pending}
      >
        {t('Send a new code')}
      </button>
    </form>
  );
}
