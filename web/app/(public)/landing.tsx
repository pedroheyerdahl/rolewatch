import type { Metadata } from 'next';
import { LandingAnalytics, LandingLink } from '../../components/landing-analytics';
import { openSignupEnabled, signupEntryPath } from '../../lib/auth-mode';
import { googleAdsSignupSettings } from '../../lib/google-ads';
import {
  campaignPath,
  campaignQuery,
  encodeJsonLd,
  inviteRequestPath,
  landingPaths,
  siteOrigin,
} from '../../lib/public-site';
import type { Locale } from '../../lib/locale';
import { landingCopy } from './landing-copy';
import LandingDotOrbit from './landing-dot-orbit';
import { SearchFlowMotion, Walkthrough } from './landing-playback';
import { PublicFooter } from './public-footer';
import { canOpenWorkspace, PublicHeader } from './public-header';
import './landing.css';

export type LandingSearchParams = Promise<Record<string, string | string[] | undefined>>;

export function landingMetadata(locale: Locale): Metadata {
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
  locale: Locale;
  searchParams: LandingSearchParams;
}) {
  const copy = landingCopy[locale];
  const openWorkspace = await canOpenWorkspace();
  const openSignup = openSignupEnabled();
  const query = await searchParams;
  const campaign = campaignQuery(query);
  const registrationPath = signupEntryPath(campaign, 'landing');
  const requestingInvite = !openWorkspace && !openSignup;
  const landingEvent = openWorkspace
    ? undefined
    : requestingInvite
      ? 'invite-cta-clicked'
      : 'signup-cta-clicked';
  const matchesDestination = openWorkspace
    ? '/inbox'
    : requestingInvite
      ? campaignPath(inviteRequestPath, campaign)
      : registrationPath;
  const matchesLabel = requestingInvite ? copy.requestInvite : copy.findMatches;
  const websiteId = process.env.UMAMI_WEBSITE_ID;
  return (
    <div className="landing">
      <LandingAnalytics
        websiteId={websiteId}
        messages={websiteId || googleAdsSignupSettings() ? copy.analyticsChoice : undefined}
      />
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
      <PublicHeader
        locale={locale}
        campaign={campaign}
        languageLinks={Object.fromEntries(
          Object.entries(landingPaths).map(([language, path]) => [
            language,
            campaignPath(path, campaign),
          ]),
        )}
        signupHref={registrationPath}
        trackSignup
      />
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

          <SearchFlowMotion label={copy.search.title}>
            {(
              [
                ['index-node', copy.search.index, 'M3 5h18v4H3zm0 6h18v4H3zm0 6h18v4H3z'],
                ['match-node', copy.search.match, 'M4 7h16M4 17h16M8 4v6m8 4v6'],
                ['inbox-node', copy.search.inbox, 'M3 12l2.8-7h12.4l2.8 7v7H3zm0 0h5l2 3h4l2-3h5'],
                [
                  'decisions-node',
                  copy.search.decisions,
                  'm3 7 2 2 4-4m4 2h8M4 15l4 4m0-4-4 4m9-2h8',
                ],
              ] as const
            ).map(([node, [title, detail], icon]) => (
              <div className={`flow-node ${node}`} key={node}>
                <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true">
                  <path d={icon} />
                </svg>
                <strong>{title}</strong>
                <small>{detail}</small>
                {node !== 'decisions-node' && (
                  <svg className="flow-link" viewBox="0 0 32 12" aria-hidden="true">
                    <path d="M0 6h30m-5-4 5 4-5 4" />
                    <path className="flow-pulse" d="M0 6h27" />
                  </svg>
                )}
              </div>
            ))}
            <figcaption>{copy.search.caption}</figcaption>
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
      <PublicFooter campaign={campaign} locale={locale} />
    </div>
  );
}

function Demo({
  recording,
  copy,
}: {
  recording: 'setup' | 'management' | 'stats';
  copy: (typeof landingCopy)[Locale];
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
