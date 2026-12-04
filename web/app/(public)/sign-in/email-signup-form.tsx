'use client';

import { useActionState } from 'react';
import type { SignupResult, VerificationResult } from './entry-actions';

export function EmailSignupForm({
  action,
}: {
  action: (previous: SignupResult, data: FormData) => Promise<SignupResult>;
}) {
  const [result, submit, pending] = useActionState(action, null);

  return (
    <form action={submit} className="entry-form signup-form">
      <div className="signup-name">
        <label>
          First name
          <input
            name="firstName"
            autoComplete="given-name"
            required
            maxLength={100}
            defaultValue={result?.fields.firstName}
          />
        </label>
        <label>
          Last name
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
        Email address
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
        Password
        <input
          name="password"
          type="password"
          autoComplete="new-password"
          required
          maxLength={1024}
        />
      </label>
      <label>
        Confirm password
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
          {result.error}
        </p>
      )}
      <button className="button-link" type="submit" disabled={pending}>
        {pending ? 'Creating account…' : 'Create account'}
      </button>
    </form>
  );
}

export function EmailVerificationForm({
  action,
}: {
  action: (previous: VerificationResult, data: FormData) => Promise<VerificationResult>;
}) {
  const [result, submit, pending] = useActionState(action, null);

  return (
    <form action={submit} className="entry-form signup-form">
      <label>
        Verification code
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
            {result.error}
          </p>
        ) : (
          <p role="status">We sent a new code.</p>
        ))}
      <button className="button-link" type="submit" disabled={pending}>
        Verify email
      </button>
      <button
        className="button-link quiet"
        type="submit"
        name="operation"
        value="resend"
        formNoValidate
        disabled={pending}
      >
        Send a new code
      </button>
    </form>
  );
}
