import Image from 'next/image';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import type { Metadata } from 'next';
import type { CSSProperties } from 'react';
import {
  enabledSocialProviders,
  openSignupEnabled,
  pilotEnabled,
  signupMode,
  signupPath,
} from '../../../lib/auth-mode';
import appleMark from './apple.png';
import googleMark from './google-g.png';
import linkedinMark from './linkedin.png';
import microsoftMark from './microsoft.png';
import {
  signupVerificationEmail,
  startEmailSignup,
  submitInviteRequest,
  verifyEmailSignup,
} from './entry-actions';
import { EmailSignupForm, EmailVerificationForm } from './email-signup-form';
import { InviteRequestForm } from './invite-request-form';
import './sign-in.css';

export const dynamic = 'force-dynamic';

const providerMarks = {
  google: googleMark,
  microsoft: microsoftMark,
  linkedin: linkedinMark,
  apple: appleMark,
};

const radarOpenings = [
  {
    role: 'Customer Support Specialist',
    company: 'Cedar Labs',
    bearing: 252,
    distance: '76%',
    tag: 'right',
  },
  {
    role: 'Backend Engineer',
    company: 'Northline Systems',
    bearing: 230,
    distance: '65%',
    tag: 'right',
  },
  {
    role: 'Data Analyst',
    company: 'Juniper Works',
    bearing: 208,
    distance: '88%',
    tag: 'left',
  },
];

type EntryPageProps = {
  searchParams: Promise<{ problem?: string; request?: string; mode?: string; verify?: string }>;
};

export async function generateMetadata({ searchParams }: EntryPageProps): Promise<Metadata> {
  const { mode, verify } = await searchParams;
  if (signupMode(mode) && verify === '1') return { title: 'Verify your email | Rolewatch' };
  return { title: signupMode(mode) ? 'Sign up | Rolewatch' : 'Sign in | Rolewatch' };
}

export default async function SignIn({ searchParams }: EntryPageProps) {
  if (!pilotEnabled()) notFound();
  const { problem, request, mode, verify } = await searchParams;
  const open = openSignupEnabled();
  const signup = signupMode(mode);
  const verifying = signup && verify === '1';
  const email = verifying ? await signupVerificationEmail(signup) : undefined;
  const requesting = !signup && !open && request === 'invite';
  const heading = requesting
    ? 'Request a beta invite'
    : verifying
      ? 'Verify your email'
      : signup
        ? 'Sign up for Rolewatch'
        : 'Sign in to Rolewatch';
  const authStart = signup ? `/auth/start?mode=${signup}` : '/auth/start';
  const providerQuery = signup ? '&provider=' : '?provider=';
  const providers = enabledSocialProviders();
  const divider = providers.length > 0 && <div className="sign-in-divider">or</div>;
  const inviteNotice = !open && (
    <div className="sign-in-beta">
      <p>Rolewatch is invite-only during beta.</p>
      <a href="/sign-in?request=invite">Request an invite</a>
    </div>
  );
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
    <div className="public-shell sign-in-shell">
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
          <h1>{heading}</h1>
          {(requesting || (signup && !verifying)) && (
            <p>
              <Link href="/privacy" prefetch={false}>
                Privacy notice
              </Link>
            </p>
          )}
          {requesting ? (
            <InviteRequestForm action={submitInviteRequest} />
          ) : verifying ? (
            <>
              {email ? (
                <>
                  <p>
                    Enter the six-digit code we sent to <strong>{email}</strong>.
                  </p>
                  <EmailVerificationForm action={verifyEmailSignup.bind(null, signup)} />
                </>
              ) : (
                <p role="alert">
                  This verification expired. Start signup again to request a new code.
                </p>
              )}
              <a className="sign-in-back" href={signupPath(signup)}>
                Back to sign up
              </a>
            </>
          ) : (
            <>
              {signup && problem === 'password-confirmation' ? (
                <p>Finish signing up here by confirming your password.</p>
              ) : (
                signup === 'invite' && !error && <p>Use the email address on your invitation.</p>
              )}
              {error && (
                <p className="error" role="alert">
                  {error}
                </p>
              )}
              {signup && inviteNotice}
              {signup && <EmailSignupForm action={startEmailSignup.bind(null, signup)} />}
              {(!signup || providers.length > 0) && (
                <div className="sign-in-options">
                  {signup && divider}
                  {providers.map(({ id, label }) => (
                    <a
                      key={id}
                      className={`button-link quiet provider-sign-in ${id}-sign-in`}
                      href={`${authStart}${providerQuery}${id}`}
                    >
                      <Image src={providerMarks[id]} width={22} height={22} alt="" unoptimized />
                      Continue with {label}
                    </a>
                  ))}
                  {!signup && (
                    <>
                      {divider}
                      <a className="button-link quiet" href={authStart}>
                        Continue with email
                      </a>
                    </>
                  )}
                </div>
              )}
              {signup && (
                <p>
                  Already have an account? <a href="/sign-in">Sign in</a>
                </p>
              )}
              {!signup && inviteNotice}
            </>
          )}
        </div>
        {requesting && (
          <a className="sign-in-back" href="/sign-in">
            Back to sign in
          </a>
        )}
      </main>
      <SignInRadar />
    </div>
  );
}

function SignInRadar() {
  return (
    <aside className="sign-in-preview" aria-labelledby="search-preview-title">
      <div className="sign-in-preview-content">
        <h2 id="search-preview-title">
          Don’t let your next job fly <span>under the radar.</span>
        </h2>
        <p>Discover openings beyond your usual job boards.</p>
      </div>
      <label className="sign-in-radar-pause">
        <input type="checkbox" />
        Pause animation
      </label>

      <div className="sign-in-radar">
        <div className="sign-in-radar-face" aria-hidden="true">
          <span className="sign-in-radar-sweep" />
        </div>
        <ul role="list" aria-label="Sample job openings" className="sign-in-radar-openings">
          {radarOpenings.map(({ role, company, bearing, distance, tag }) => (
            <li
              key={role}
              data-label-side={tag}
              style={{ '--bearing': bearing, '--distance': distance } as CSSProperties}
            >
              <span className="sign-in-radar-blip" aria-hidden="true" />
              <div className="sign-in-radar-tag">
                <strong>{role}</strong>
                <span>{company}</span>
              </div>
            </li>
          ))}
        </ul>
      </div>
    </aside>
  );
}
