import { withAuth } from '@workos-inc/authkit-nextjs';
import type { Metadata } from 'next';
import Link from 'next/link';
import { LandingAnalytics, LandingLink } from '../../components/landing-analytics';
import { Popup } from '../../components/popup';
import { WorkspaceIcon } from '../../components/workspace-icon';
import { openSignupEnabled, pilotEnabled, signupEntryPath } from '../../lib/auth-mode';
import {
  campaignQuery,
  encodeJsonLd,
  inviteRequestPath,
  inviteSource,
  landingPaths,
  siteOrigin,
  withInviteSource,
  type LandingLocale,
} from '../../lib/public-site';
import { landingCopy } from './landing-copy';
import LandingDotOrbit from './landing-dot-orbit';
import { SearchFlowMotion, Walkthrough } from './landing-playback';
import { PublicFooter } from './public-footer';
import './landing.css';

export type LandingSearchParams = Promise<Record<string, string | string[] | undefined>>;

export function landingMetadata(locale: LandingLocale): Metadata {
  const { title, description, previewAlt, socialLocale } = landingCopy[locale];
  const path = landingPaths[locale];
  return {
    title,
    description,
    alternates: {
      canonical: path,
      languages: { ...landingPaths, 'x-default': landingPaths.en },
    },
    openGraph: {
      title,
      description,
      url: path,
      type: 'website',
      locale: socialLocale,
      images: [
        {
          url: '/landing/management-light-desktop.webp',
          width: 1090,
          height: 640,
          alt: previewAlt,
        },
      ],
    },
    verification: {
      google: 'CfCrA4V8Y9bUyAJeDwiABEGPKWSuAndIbJcHty-OC1s',
      other: { 'msvalidate.01': 'A5A383B9EDB480BFF11C5D875E7BBAB5' },
    },
  };
}

export default async function Landing({
  locale,
  searchParams,
}: {
  locale: LandingLocale;
  searchParams: LandingSearchParams;
}) {
  const copy = landingCopy[locale];
  const openWorkspace = !pilotEnabled() || Boolean((await withAuth()).user);
  const openSignup = openSignupEnabled();
  const query = await searchParams;
  const campaign = campaignQuery(query);
  const registrationPath = signupEntryPath(campaign);
  const campaignSuffix = campaign.size ? `?${campaign}` : '';
  const source = inviteSource(query.utm_source);
  const requestingInvite = !openWorkspace && !openSignup;
  const landingEvent = openWorkspace
    ? undefined
    : requestingInvite
      ? 'invite-cta-clicked'
      : 'signup-cta-clicked';
  const matchesDestination = openWorkspace
    ? '/inbox'
    : requestingInvite
      ? withInviteSource(inviteRequestPath, source)
      : registrationPath;
  const matchesLabel = requestingInvite ? copy.requestInvite : copy.findMatches;
  return (
    <div className="landing">
      <LandingAnalytics websiteId={process.env.UMAMI_WEBSITE_ID} />
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{
          __html: encodeJsonLd({
            '@context': 'https://schema.org',
            '@type': 'WebSite',
            name: 'Rolewatch',
            url: siteOrigin,
            inLanguage: locale,
          }),
        }}
      />
      <a className="skip-link" href="#public-content">
        {copy.skipLink}
      </a>
      <header className="public-header page-width">
        <Link className="brand" href={landingPaths[locale]} prefetch={false}>
          <span className="brand-mark" aria-hidden="true" />
          Rolewatch
        </Link>
        <div className="header-actions">
          <Popup className="language-switch">
            <summary aria-label={copy.languageMenu}>
              <WorkspaceIcon name="globe" />
            </summary>
            <ul className="popup-panel">
              {(Object.keys(landingPaths) as LandingLocale[]).map((language) => {
                const option = (
                  <>
                    {landingCopy[language].languageName}
                    <svg className="language-flag" aria-hidden="true" focusable="false">
                      <use href={`/landing/language-flags.svg#${language}`} />
                    </svg>
                  </>
                );
                return (
                  <li key={language} lang={language}>
                    {language === locale ? (
                      <span aria-current="page">{option}</span>
                    ) : (
                      <a href={`${landingPaths[language]}${campaignSuffix}`} hrefLang={language}>
                        {option}
                      </a>
                    )}
                  </li>
                );
              })}
            </ul>
          </Popup>
          <nav className="auth-links" aria-label={copy.account}>
            {openWorkspace ? (
              <LandingLink href={matchesDestination}>{copy.workspace}</LandingLink>
            ) : (
              <>
                <Link href={withInviteSource('/sign-in', source)}>{copy.signIn}</Link>
                {openSignup && (
                  <LandingLink href={registrationPath} event="signup-cta-clicked">
                    {copy.signUp}
                  </LandingLink>
                )}
              </>
            )}
          </nav>
        </div>
      </header>
      <main id="public-content" tabIndex={-1}>
        <section className="hero" aria-labelledby="welcome-title">
          <LandingDotOrbit labels={copy.orbit} />
          <div className="page-width">
            <div className="hero-copy">
              <h1 id="welcome-title">{copy.hero}</h1>
              <p>{copy.intro}</p>
              <LandingLink href={matchesDestination} event={landingEvent} className="button-link">
                {matchesLabel}
              </LandingLink>
              {requestingInvite && <p className="entry-note">{copy.inviteNote}</p>}
            </div>
          </div>
        </section>
        <Demo recording="setup" copy={copy} />
        <Demo recording="management" copy={copy} />
        <section className="engine page-width" aria-labelledby="engine-title">
          <div className="engine-intro">
            <h2 id="engine-title" className="section-title">
              {copy.search.title}
            </h2>
            <div>
              {copy.search.paragraphs.map((paragraph) => (
                <p key={paragraph}>{paragraph}</p>
              ))}
            </div>
          </div>

          <SearchFlowMotion label={copy.search.diagramLabel}>
            <svg
              className="flow-edges"
              viewBox="0 0 1000 430"
              preserveAspectRatio="none"
              aria-hidden="true"
            >
              <defs>
                <marker
                  id="flow-arrow"
                  viewBox="0 0 8 8"
                  refX="7"
                  refY="4"
                  markerWidth="8"
                  markerHeight="8"
                  orient="auto-start-reverse"
                >
                  <path
                    d="M1 1l5 3-5 3"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.15"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </marker>
              </defs>
              <path className="flow-edge" d="M280 152H379" markerEnd="url(#flow-arrow)" />
              <path className="flow-edge" d="M620 152H719" markerEnd="url(#flow-arrow)" />
              <path className="flow-edge" d="M840 220V275" markerEnd="url(#flow-arrow)" />
              <path
                className="flow-edge secondary"
                d="M719 342H530Q500 342 500 312V221"
                markerEnd="url(#flow-arrow)"
              />
              <path className="flow-pulse" pathLength="100" d="M281 152H375" />
              <path className="flow-pulse pulse-match" pathLength="100" d="M621 152H715" />
              <path className="flow-pulse pulse-decision" pathLength="100" d="M840 221V271" />
              <path
                className="flow-pulse pulse-return"
                pathLength="100"
                d="M718 342H530Q500 342 500 312V226"
              />
            </svg>

            <div className="flow-node brief-node">
              <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M4 7h16M4 17h16M8 4v6m8 4v6" />
              </svg>
              <strong>{copy.search.brief[0]}</strong>
              <small>{copy.search.brief[1]}</small>
            </div>
            <div className="flow-node search-node">
              <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true">
                <circle cx="11" cy="11" r="7" />
                <path d="m16 16 4 4m-9-12v6m-3-3h6" />
              </svg>
              <strong>{copy.search.adaptive}</strong>
              <div className="flow-process">
                {copy.search.process.map((step) => (
                  <span key={step}>{step}</span>
                ))}
              </div>
            </div>
            <div className="flow-node inbox-node">
              <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M3 12l2.8-7h12.4l2.8 7v7H3zm0 0h5l2 3h4l2-3h5" />
              </svg>
              <strong>{copy.search.inbox[0]}</strong>
              <small>{copy.search.inbox[1]}</small>
            </div>
            <div className="flow-node decisions-node">
              <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d="m3 7 2 2 4-4m4 2h8M4 15l4 4m0-4-4 4m9-2h8" />
              </svg>
              <strong>{copy.search.decisions[0]}</strong>
              <small>{copy.search.decisions[1]}</small>
            </div>
            <div className="flow-return-line" aria-hidden="true">
              <svg viewBox="0 0 23 175" preserveAspectRatio="none">
                <defs>
                  <marker
                    id="mobile-return-arrow"
                    viewBox="0 0 8 8"
                    refX="6"
                    refY="4"
                    markerWidth="7"
                    markerHeight="7"
                    orient="auto"
                  >
                    <path
                      d="M1 1l5 3-5 3"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.15"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </marker>
                </defs>
                <path
                  className="flow-edge secondary"
                  d="M1 174H12Q22 174 22 164V11Q22 1 12 1H2"
                  markerEnd="url(#mobile-return-arrow)"
                />
                <path
                  className="flow-pulse pulse-return"
                  pathLength="100"
                  d="M1 174H12Q22 174 22 164V11Q22 1 12 1H3"
                />
              </svg>
            </div>
            <figcaption className="flow-return-label">{copy.search.feedback}</figcaption>
          </SearchFlowMotion>
        </section>

        <Demo recording="stats" copy={copy} />

        <section className="closing page-width" aria-labelledby="closing-title">
          <h2 className="section-title" id="closing-title">
            {copy.closing}
          </h2>
          <LandingLink href={matchesDestination} event={landingEvent} className="button-link">
            {matchesLabel}
          </LandingLink>
        </section>
      </main>
      <PublicFooter source={source} locale={locale} />
    </div>
  );
}

function Demo({
  recording,
  copy,
}: {
  recording: 'setup' | 'management' | 'stats';
  copy: (typeof landingCopy)[LandingLocale];
}) {
  const demo = copy[recording];
  const titleId = `${recording}-title`;
  const reverse = recording === 'management';
  return (
    <section className="demo page-width" aria-labelledby={titleId}>
      <div className={reverse ? 'demo-grid reverse' : 'demo-grid'}>
        <div className={reverse ? 'demo-summary' : undefined}>
          <h2 className="section-title" id={titleId}>
            {demo.title}
          </h2>
          <ol className="demo-steps">
            {demo.steps.map(([heading, detail]) => (
              <li key={heading}>
                <strong>{heading}</strong>
                <br />
                {detail}
              </li>
            ))}
          </ol>
          {copy.demoNote && <p className="demo-note">{copy.demoNote}</p>}
        </div>
        <Walkthrough
          recording={recording}
          label={demo.label}
          posterAlt={demo.posterAlt}
          videoLabel={demo.videoLabel}
          playbackLabels={copy.playback}
        />
      </div>
    </section>
  );
}
