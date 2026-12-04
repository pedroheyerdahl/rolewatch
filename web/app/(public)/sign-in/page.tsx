import { isIP } from 'node:net';
import { headers } from 'next/headers';
import { notFound } from 'next/navigation';
import type { Metadata } from 'next';
import { apiOrigin } from '../../../lib/api-upstream';
import {
  enabledSocialProviders,
  openSignupEnabled,
  pilotEnabled,
  signupMode,
} from '../../../lib/auth-mode';
import { GoogleSignIn } from './google-sign-in';
import { InviteRequestForm, type InviteRequestResult } from './invite-request-form';

export const dynamic = 'force-dynamic';

type EntryPageProps = {
  searchParams: Promise<{ problem?: string; request?: string; mode?: string }>;
};

export async function generateMetadata({ searchParams }: EntryPageProps): Promise<Metadata> {
  const { mode } = await searchParams;
  return { title: signupMode(mode) ? 'Sign up | Rolewatch' : 'Sign in | Rolewatch' };
}

const requestsByIp = new Map<string, number>();
let requestWindow = 0;

function allowInviteRequest(ip: string) {
  const hour = Math.floor(Date.now() / (60 * 60 * 1000));
  if (hour !== requestWindow) {
    requestsByIp.clear();
    requestWindow = hour;
  }
  const attempts = requestsByIp.get(ip) ?? 0;
  if (attempts >= 10) return false;
  requestsByIp.set(ip, attempts + 1);
  return true;
}

async function submitInviteRequest(
  _previous: InviteRequestResult,
  formData: FormData,
): Promise<InviteRequestResult> {
  'use server';
  if (!pilotEnabled() || openSignupEnabled()) notFound();
  const email = formData.get('email');
  if (typeof email !== 'string' || !email.trim() || email.length > 254) {
    return { error: 'Enter a valid email address.' };
  }
  if (process.env.RAILWAY_ENVIRONMENT_ID) {
    const ip = (await headers()).get('x-real-ip') ?? '';
    if (isIP(ip) && !allowInviteRequest(ip)) {
      return { error: 'Too many requests. Try again later.' };
    }
  }
  const response = await fetch(`${apiOrigin()}/internal/invite-requests`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ email }),
    cache: 'no-store',
    signal: AbortSignal.timeout(5_000),
  }).catch(() => null);
  if (response?.ok) return { submitted: true };
  return {
    error:
      response?.status === 422
        ? 'Enter a valid email address.'
        : 'We couldn’t submit your request. Try again.',
  };
}

export default async function SignIn({ searchParams }: EntryPageProps) {
  if (!pilotEnabled()) notFound();
  const { problem, request, mode } = await searchParams;
  const open = openSignupEnabled();
  const signup = signupMode(mode);
  const requesting = !signup && !open && request === 'invite';
  const authStart = signup ? `/auth/start?mode=${signup}` : '/auth/start';
  const providerQuery = signup ? '&provider=' : '?provider=';
  const error =
    problem === 'invite'
      ? open
        ? 'Use an account with a verified email address.'
        : 'Use the email address that received your Rolewatch invitation.'
      : problem === 'full'
        ? 'The pilot is full. If you already joined, sign in with the email address you used to sign up.'
        : problem === 'blocked'
          ? 'This workspace is blocked. Contact the pilot owner if you need help.'
          : problem === 'session'
            ? 'We couldn’t sign you in. Please try again.'
            : null;
  return (
    <div className="public-shell">
      <a className="skip-link" href="#public-content">
        Skip to content
      </a>
      <header className="public-header">
        {/* eslint-disable-next-line @next/next/no-html-link-for-pages -- Leaving sign-in uses a full page navigation. */}
        <a className="brand" href="/">
          <span className="brand-mark" aria-hidden="true" />
          Rolewatch
        </a>
      </header>
      <main id="public-content" className="sign-in" tabIndex={-1}>
        <div className="sign-in-panel">
          {requesting ? (
            <>
              <h1>Request a beta invite</h1>
              <InviteRequestForm action={submitInviteRequest} />
            </>
          ) : (
            <>
              <h1>{signup ? 'Sign up for Rolewatch' : 'Sign in to Rolewatch'}</h1>
              {signup === 'invite' && !error && <p>Use the email address on your invitation.</p>}
              {error && (
                <p className="error" role="alert">
                  {error}
                </p>
              )}
              <div className="sign-in-options">
                {enabledSocialProviders().map(({ id, label }) => {
                  const href = `${authStart}${providerQuery}${id}`;
                  return id === 'google' ? (
                    <GoogleSignIn key={id} href={href} />
                  ) : (
                    <a key={id} className="button-link quiet" href={href}>
                      Continue with {label}
                    </a>
                  );
                })}
                <a className="button-link quiet" href={authStart}>
                  Continue with email
                </a>
              </div>
              {!open && !signup && (
                <div className="sign-in-beta">
                  <p>Rolewatch is invite-only during beta.</p>
                  <p>
                    Want to check it out? <a href="/sign-in?request=invite">Request an invite</a>
                  </p>
                </div>
              )}
            </>
          )}
        </div>
        {requesting && (
          <a className="sign-in-back" href="/sign-in">
            Back to sign in
          </a>
        )}
      </main>
    </div>
  );
}
