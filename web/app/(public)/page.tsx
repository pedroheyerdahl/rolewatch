import { withAuth } from '@workos-inc/authkit-nextjs';
import type { Metadata } from 'next';
import Link from 'next/link';
import { openSignupEnabled, pilotEnabled, signupPath } from '../../lib/auth-mode';
import {
  encodeJsonLd,
  inviteRequestPath,
  remoteJobGuidePaths,
  siteOrigin,
  withInviteSource,
} from '../../lib/public-site';
import LandingDotOrbit from './landing-dot-orbit';
import { SearchFlowMotion, Walkthrough } from './landing-playback';
import { PublicFooter } from './public-footer';
import './landing.css';

export const dynamic = 'force-dynamic';
const title = 'Rolewatch | AI job search and matching';
const description =
  'Rolewatch’s AI searches beyond job boards and screens openings for fit. Review your best matches and track applications in one inbox.';

export const metadata: Metadata = {
  title,
  description,
  alternates: { canonical: '/' },
  openGraph: {
    title,
    description,
    url: '/',
    type: 'website',
    images: [
      {
        url: '/landing/management-light-desktop.webp',
        width: 1090,
        height: 640,
        alt: 'The Rolewatch job inbox and a selected role’s fit assessment',
      },
    ],
  },
  verification: {
    google: 'CfCrA4V8Y9bUyAJeDwiABEGPKWSuAndIbJcHty-OC1s',
    other: { 'msvalidate.01': 'A5A383B9EDB480BFF11C5D875E7BBAB5' },
  },
};

export default async function Landing({
  searchParams,
}: {
  searchParams: Promise<{ utm_source?: string | string[] }>;
}) {
  const pilot = pilotEnabled();
  const session = pilot ? await withAuth() : null;
  const openSignup = openSignupEnabled();
  const registrationPath = signupPath('register');
  const destination = pilot && !session?.user ? '/sign-in' : '/inbox';
  const { utm_source: source } = await searchParams;
  const requestingInvite = destination === '/sign-in' && !openSignup;
  const matchesDestination = requestingInvite
    ? withInviteSource(inviteRequestPath, source)
    : destination === '/sign-in'
      ? registrationPath
      : destination;
  const matchesLabel = requestingInvite ? 'Request an invite' : 'Find my matches';

  return (
    <div className="landing">
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{
          __html: encodeJsonLd({
            '@context': 'https://schema.org',
            '@type': 'WebSite',
            name: 'Rolewatch',
            url: siteOrigin,
          }),
        }}
      />
      <a className="skip-link" href="#public-content">
        Skip to content
      </a>
      <header className="public-header page-width">
        <Link className="brand" href="/">
          <span className="brand-mark" aria-hidden="true" />
          Rolewatch
        </Link>
        <nav className="auth-links" aria-label="Account">
          {destination === '/inbox' ? (
            <Link href="/inbox">Open workspace</Link>
          ) : (
            <>
              <Link href={withInviteSource('/sign-in', source)}>Sign in</Link>
              {openSignup && <Link href={registrationPath}>Sign up</Link>}
            </>
          )}
        </nav>
      </header>
      <main id="public-content" tabIndex={-1}>
        <section className="hero" aria-labelledby="welcome-title">
          <LandingDotOrbit />
          <div className="page-width">
            <div className="hero-copy">
              <h1 id="welcome-title">Find jobs that fit, beyond the usual boards.</h1>
              <p>
                Rolewatch uses your résumé and preferences to find openings, then screens them for
                your experience and where you can work.
              </p>
              <a className="button-link" href={matchesDestination}>
                {matchesLabel}
              </a>
              {pilot && (
                <p className="entry-note">
                  {openSignup ? 'Limited pilot places available.' : 'Invite-only during the pilot.'}
                </p>
              )}
              <nav className="guide-languages" aria-label="Remote job search guides">
                <Link href={withInviteSource(remoteJobGuidePaths.en, source)}>
                  Remote job search guide
                </Link>
                <Link href={withInviteSource(remoteJobGuidePaths['pt-BR'], source)} lang="pt-BR">
                  Guia em português
                </Link>
                <Link href={withInviteSource(remoteJobGuidePaths.es, source)} lang="es">
                  Guía en español
                </Link>
              </nav>
            </div>
          </div>
        </section>
        <section className="demo page-width" aria-labelledby="demo-title">
          <div className="demo-grid">
            <div>
              <h2 className="section-title" id="demo-title">
                From résumé to first matches
              </h2>
              <ol className="demo-steps">
                <li>
                  <strong>Import your résumé</strong>
                  <br />
                  Review the profile Rolewatch drafts.
                </li>
                <li>
                  <strong>Set your preferences</strong>
                  <br />
                  Choose your target roles, where you live, and how you want to work.
                </li>
                <li>
                  <strong>Run your first search</strong>
                  <br />
                  See the results in your inbox.
                </li>
              </ol>
            </div>
            <Walkthrough
              recording="setup"
              label="Rolewatch setup and first search recording"
              posterAlt="The Rolewatch résumé import screen"
              videoLabel="PDF résumé autofill, suggested search targets, country of residence, remote work preferences, and matches in customer success and customer support"
            />
          </div>
        </section>
        <section className="demo page-width" aria-labelledby="manage-title">
          <div className="demo-grid reverse">
            <div className="demo-summary">
              <h2 className="section-title" id="manage-title">
                Manage matches and applications
              </h2>
              <ol className="demo-steps">
                <li>
                  <strong>Review your matches</strong>
                  <br />
                  See why a role fits and what to confirm.
                </li>
                <li>
                  <strong>Apply or skip</strong>
                  <br />
                  Mark applications and save optional skip reasons.
                </li>
                <li>
                  <strong>Track every stage</strong>
                  <br />
                  Update the role as the hiring process moves forward.
                </li>
              </ol>
            </div>
            <Walkthrough
              recording="management"
              label="Rolewatch match and application management recording"
              posterAlt="The Rolewatch job inbox with Backend Engineer, DevOps Engineer, and Platform Engineer examples"
              videoLabel="Skipping a DevOps Engineer role with a reason, marking a Backend Engineer role as applied, and updating the application to Recruiter screen"
            />
          </div>
        </section>
        <section className="engine page-width" aria-labelledby="engine-title">
          <div className="engine-intro">
            <h2 id="engine-title" className="section-title">
              A deep search built around you
            </h2>
            <div>
              <p>
                Rolewatch starts with your résumé and search brief, then uses multi-step deep
                research to find the work you want.
              </p>
              <p>
                It checks all known hiring platforms and follows hidden leads to company career
                pages. It searches by keyword and meaning, so it finds good matches under titles
                you’d never think to type.
              </p>
              <p>
                Rolewatch verifies openings at the source, then uses AI to screen and rank them
                against your preferences. The best matches rise to the top of your inbox.
              </p>
            </div>
          </div>

          <SearchFlowMotion label="Your résumé and search brief guide adaptive search. Verified matches go to your inbox, where you can decide which roles to pursue and track your applications. Recent applications and skip reasons help guide future searches.">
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
              <strong>Your résumé and search brief</strong>
              <small>Experience, location, pay</small>
            </div>
            <div className="flow-node search-node">
              <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true">
                <circle cx="11" cy="11" r="7" />
                <path d="m16 16 4 4m-9-12v6m-3-3h6" />
              </svg>
              <strong>Adaptive search</strong>
              <div className="flow-process">
                <span>Expand queries</span>
                <span>Follow leads</span>
                <span>Verify</span>
              </div>
            </div>
            <div className="flow-node inbox-node">
              <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M3 12l2.8-7h12.4l2.8 7v7H3zm0 0h5l2 3h4l2-3h5" />
              </svg>
              <strong>Verified matches</strong>
              <small>Screened and ranked by AI</small>
            </div>
            <div className="flow-node decisions-node">
              <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d="m3 7 2 2 4-4m4 2h8M4 15l4 4m0-4-4 4m9-2h8" />
              </svg>
              <strong>Apply or skip</strong>
              <small>Pick roles and track applications</small>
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
            <figcaption className="flow-return-label">
              Recent decisions help guide future searches
            </figcaption>
          </SearchFlowMotion>
        </section>

        <section className="demo page-width" aria-labelledby="stats-title">
          <div className="demo-grid">
            <div>
              <h2 className="section-title" id="stats-title">
                Strengthen your profile for the roles you want
              </h2>
              <ol className="demo-steps">
                <li>
                  <strong>Follow application outcomes</strong>
                  <br />
                  See how many applications reached an interview or offer and where they closed.
                </li>
                <li>
                  <strong>Compare skills by role</strong>
                  <br />
                  See what the jobs you apply to ask for and which skills your profile shows.
                </li>
                <li>
                  <strong>Improve your résumé and skills</strong>
                  <br />
                  Get suggestions for what to document and what to practice, with examples from job
                  postings.
                </li>
              </ol>
            </div>
            <Walkthrough
              recording="stats"
              label="Rolewatch Stats & Trends recording"
              posterAlt="Application flow chart showing the recorded stages and outcomes of 24 example applications"
              videoLabel="Application outcomes and daily application counts, a comparison of Data Analyst and Analytics Engineer postings, and tips for building and documenting dbt and dimensional modeling skills"
            />
          </div>
        </section>

        <section className="closing page-width" aria-labelledby="closing-title">
          <h2 className="section-title" id="closing-title">
            Ready to find your next role?
          </h2>
          <a className="button-link" href={matchesDestination}>
            {matchesLabel}
          </a>
        </section>
      </main>
      <PublicFooter />
    </div>
  );
}
