import { translator } from '../../../lib/locale';
import { getLocale } from '../../../lib/server-locale';
import { publicMessages, type PublicMessage } from '../public-messages';
import { randomInt } from 'node:crypto';
import Image from 'next/image';
import Link from 'next/link';
import { notFound, redirect } from 'next/navigation';
import type { Metadata } from 'next';
import {
  enabledSocialProviders,
  openSignupEnabled,
  pilotEnabled,
  signupEntryPath,
  signupMode,
  signupPath,
} from '../../../lib/auth-mode';
import { previewChanged } from '../../../lib/guest-preview';
import {
  campaignPath,
  campaignQuery,
  inviteRequestPath,
  inviteSource,
  previewRevision,
  previewRevisionParam,
  signupEntryParam,
  withPreviewRevision,
} from '../../../lib/public-site';
import { LandingAnalytics, SignupAttribution } from '../../../components/landing-analytics';
import { findGuideVisit } from '../../../lib/guides';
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
import { PublicHeader } from '../public-header';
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

type EntryView = 'sign-in' | 'request-invite' | 'signup' | 'verify';

const entryText = {
  'sign-in': { title: 'Sign in', heading: 'Sign in to Rolewatch' },
  'request-invite': { title: 'Request a beta invite', heading: 'Request a beta invite' },
  signup: { title: 'Sign up', heading: 'Sign up for Rolewatch' },
  verify: { title: 'Verify your email', heading: 'Verify your email' },
} as const satisfies Record<EntryView, Record<'title' | 'heading', PublicMessage>>;

function entryView({ mode, verify, request }: Awaited<EntryPageProps['searchParams']>): EntryView {
  if (signupMode(mode)) return verify === '1' ? 'verify' : 'signup';
  return request === 'invite' && !openSignupEnabled() ? 'request-invite' : 'sign-in';
}

export async function generateMetadata({ searchParams }: EntryPageProps): Promise<Metadata> {
  const title = entryText[entryView(await searchParams)].title;
  const locale = await getLocale();
  return {
    title: `${translator(locale, publicMessages)(title)} | Rolewatch`,
    robots: { index: false },
  };
}

export default async function SignIn({ searchParams }: EntryPageProps) {
  if (!pilotEnabled()) notFound();
  const locale = await getLocale();
  const t = translator(locale, publicMessages);
  const query = await searchParams;
  const campaign = campaignQuery(query);
  const revision = previewRevision(query[previewRevisionParam]);
  const registrationPath = withPreviewRevision(signupEntryPath(campaign), revision);
  const signInPath = campaignPath('/sign-in', campaign);
  const { problem, request, mode, utm_source: source, [signupEntryParam]: entry } = query;
  const open = openSignupEnabled();
  const signup = signupMode(mode);
  if (!signup && open && request === 'invite') redirect(registrationPath);
  const view = entryView(query);
  const verifying = view === 'verify' && signup;
  const email = verifying ? await signupVerificationEmail(signup) : undefined;
  const requesting = view === 'request-invite';
  const websiteId = process.env.UMAMI_WEBSITE_ID;
  const recordingSignup = signup === 'register' && !verifying;
  const guideVisit = recordingSignup ? findGuideVisit(entry) : undefined;
  const explicitEntry = entry === 'landing' || Boolean(guideVisit);
  const trackEntry =
    recordingSignup && (explicitEntry || (entry === undefined && campaign.size > 0));
  const heading = t(entryText[view].heading);
  if (signup && !verifying && revision && (await previewChanged(revision))) {
    redirect(campaignPath('/preview?review=1', campaign));
  }
  const authStart = withPreviewRevision(
    signup ? `/auth/start?mode=${signup}` : '/auth/start',
    revision,
  );
  const providerQuery = authStart.includes('?') ? '&provider=' : '?provider=';
  const providers = enabledSocialProviders();
  const divider = providers.length > 0 && <div className="sign-in-divider">{t('or')}</div>;
  const inviteNotice = !open && (
    <div className="sign-in-beta">
      <p>{t('Rolewatch is invite-only during beta.')}</p>
      <a href={campaignPath(inviteRequestPath, campaign)}>{t('Request an invite')}</a>
    </div>
  );
  const problemMessages = {
    invite: open
      ? t('Use an account with a verified email address.')
      : t('Use the email address that received your Rolewatch invitation.'),
    full: t(
      'The pilot is full. If you already joined, sign in with the email address you used to sign up.',
    ),
    blocked: t('This workspace is blocked. Contact the pilot owner if you need help.'),
    session: t('We couldn’t sign you in. Please try again.'),
  };
  const error =
    typeof problem === 'string' && Object.hasOwn(problemMessages, problem)
      ? problemMessages[problem as keyof typeof problemMessages]
      : null;
  return (
    <div className="sign-in-shell">
      {trackEntry && websiteId && (
        <SignupAttribution
          websiteId={websiteId}
          campaign={campaign.toString()}
          guideVisit={guideVisit}
          explicitEntry={explicitEntry}
        />
      )}
      <PublicHeader
        locale={locale}
        campaign={campaign}
        signupHref={signup ? '#public-content' : registrationPath}
      />
      <main id="public-content" className="sign-in" tabIndex={-1}>
        <div className="sign-in-panel">
          <h1>{heading}</h1>
          {(requesting || (signup && !verifying)) && (
            <p>
              <Link href={campaignPath('/privacy', campaign)} prefetch={false}>
                {t('Privacy notice')}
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
                    {t('Enter the six-digit code we sent to')} <strong>{email}</strong>.
                  </p>
                  <EmailVerificationForm action={verifyEmailSignup.bind(null, signup)} />
                </>
              ) : (
                <p role="alert">
                  {t('This verification expired. Start signup again to request a new code.')}
                </p>
              )}
              <a className="sign-in-back" href={withPreviewRevision(signupPath(signup), revision)}>
                {t('Back to sign up')}
              </a>
            </>
          ) : (
            <>
              {signup && problem === 'password-confirmation' ? (
                <p>{t('Finish signing up here by confirming your password.')}</p>
              ) : (
                signup === 'invite' &&
                !open &&
                !error && <p>{t('Use the email address on your invitation.')}</p>
              )}
              {error && (
                <p className="error" role="alert">
                  {error}
                </p>
              )}
              {signup && inviteNotice}
              {signup && <EmailSignupForm action={startEmailSignup.bind(null, signup, revision)} />}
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
                      {t('Continue with {provider}', { provider: label })}
                    </a>
                  ))}
                  {!signup && (
                    <>
                      {divider}
                      <a className="button-link quiet" href={authStart}>
                        {t('Continue with email')}
                      </a>
                    </>
                  )}
                </div>
              )}
              {signup && (
                <p>
                  {t('Already have an account?')} <a href={signInPath}>{t('Sign in')}</a>
                </p>
              )}
              {!signup &&
                (open ? (
                  <p>
                    {t('New to Rolewatch?')} <a href={registrationPath}>{t('Sign up')}</a>
                  </p>
                ) : (
                  inviteNotice
                ))}
            </>
          )}
        </div>
        {requesting && (
          <a className="sign-in-back" href={signInPath}>
            {t('Back to sign in')}
          </a>
        )}
      </main>
      <SignInRadar initialLayoutSeed={randomInt(2 ** 32)} />
    </div>
  );
}
