import { randomInt } from 'node:crypto';
import Image from 'next/image';
import Link from 'next/link';
import { notFound, redirect } from 'next/navigation';
import type { Metadata } from 'next';
import {
  enabledSocialProviders,
  openSignupEnabled,
  pilotEnabled,
  signupMode,
  signupPath,
} from '../../../lib/auth-mode';
import {
  campaignQuery,
  inviteRequestPath,
  inviteSource,
  parseGuideSignupEntry,
  signupEntryParam,
  withInviteSource,
} from '../../../lib/public-site';
import { LandingAnalytics, SignupAttribution } from '../../../components/landing-analytics';
import { readGuideTopics } from '../../../lib/guides';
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
import { SignInRadar } from './sign-in-radar';
import './sign-in.css';

export const dynamic = 'force-dynamic';

const providerMarks = {
  google: googleMark,
  microsoft: microsoftMark,
  linkedin: linkedinMark,
  apple: appleMark,
};

type EntryPageProps = {
  searchParams: Promise<
    {
      problem?: string;
      request?: string;
      mode?: string;
      verify?: string;
    } & Record<string, string | string[] | undefined>
  >;
};

export async function generateMetadata({ searchParams }: EntryPageProps): Promise<Metadata> {
  const { mode, verify, request } = await searchParams;
  const title = signupMode(mode)
    ? verify === '1'
      ? 'Verify your email'
      : 'Sign up'
    : request === 'invite' && !openSignupEnabled()
      ? 'Request a beta invite'
      : 'Sign in';
  return { title: `${title} | Rolewatch`, robots: { index: false } };
}

export default async function SignIn({ searchParams }: EntryPageProps) {
  if (!pilotEnabled()) notFound();
  const query = await searchParams;
  const { problem, request, mode, verify, utm_source: source, [signupEntryParam]: entry } = query;
  const open = openSignupEnabled();
  const signup = signupMode(mode);
  if (!signup && open && request === 'invite') redirect(signupPath('register'));
  const verifying = signup && verify === '1';
  const email = verifying ? await signupVerificationEmail(signup) : undefined;
  const requesting = !signup && !open && request === 'invite';
  const websiteId = process.env.UMAMI_WEBSITE_ID;
  const guideVisit = signup === 'register' && !verifying ? parseGuideSignupEntry(entry) : undefined;
  const knownGuide =
    guideVisit &&
    readGuideTopics().some(({ editions }) => editions.some(({ path }) => path === guideVisit.path));
  const trackEntry = signup === 'register' && !verifying && (entry === 'landing' || knownGuide);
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
      <a href={withInviteSource(inviteRequestPath, source)}>Request an invite</a>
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
      {trackEntry && websiteId && (
        <SignupAttribution
          websiteId={websiteId}
          campaign={campaignQuery(query).toString()}
          guideVisit={guideVisit}
        />
      )}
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
            <>
              <LandingAnalytics websiteId={websiteId} />
              <InviteRequestForm action={submitInviteRequest.bind(null, inviteSource(source))} />
            </>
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
                signup === 'invite' &&
                !open &&
                !error && <p>Use the email address on your invitation.</p>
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
              {!signup &&
                (open ? (
                  <p>
                    New to Rolewatch? <a href={signupPath('register')}>Sign up</a>
                  </p>
                ) : (
                  inviteNotice
                ))}
            </>
          )}
        </div>
        {requesting && (
          <a className="sign-in-back" href="/sign-in">
            Back to sign in
          </a>
        )}
      </main>
      <SignInRadar initialLayoutSeed={randomInt(2 ** 32)} />
    </div>
  );
}
