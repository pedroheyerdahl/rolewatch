import { withAuth } from '@workos-inc/authkit-nextjs';
import type { Metadata } from 'next';
import Link from 'next/link';
import { openSignupEnabled, pilotEnabled } from '../../auth-mode';
import { LandingPlayback } from './landing-playback';
import './landing.css';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = {
  title: 'Rolewatch | AI job search and matching',
  description: 'Rolewatch’s AI searches beyond job boards and screens openings for fit. Review your best matches and track applications in one inbox.',
};

export default async function Landing() {
  const pilot = pilotEnabled();
  const session = pilot ? await withAuth() : null;
  const openSignup = openSignupEnabled();
  const destination = pilot && !session?.user ? '/sign-in' : '/app';

  return <div className="landing">
    <a className="skip-link" href="#public-content">Skip to content</a>
    <header className="public-header page-width">
      <Link className="brand" href="/"><span className="brand-mark" aria-hidden="true">◎</span>Rolewatch</Link>
      <nav className="auth-links" aria-label="Account">
        {destination === '/app' ? <Link className="primary" href="/app">Open workspace</Link> : <>
          <Link className="sign-in-link" href="/sign-in">Sign in</Link>
          {openSignup && <Link className="primary" href="/sign-in">Sign up</Link>}
        </>}
      </nav>
    </header>
    <main id="public-content" tabIndex={-1}>
      <section className="hero" aria-labelledby="welcome-title">
        <div className="page-width">
          <div className="hero-copy">
            <h1 id="welcome-title">
              <span>Job hunt far beyond the usual boards.</span>
              <em>Your best matches, all in one inbox.</em>
            </h1>
            <p>Share your résumé and describe what you’re looking for in your next role. Rolewatch’s AI runs a deep, adaptive search to find and screen openings, so you can focus on applying to the roles that fit you best.</p>
            <a className="primary" href={destination}>Find my matches</a>
            {pilot && <p className="entry-note">{openSignup ? 'Limited pilot places available.' : 'Invite-only during the pilot.'}</p>}
          </div>
        </div>
      </section>
      <section className="demo page-width" aria-labelledby="demo-title">
        <div className="demo-grid">
          <div>
            <h2 className="section-title" id="demo-title">From résumé to first matches</h2>
            <ol className="demo-steps">
              <li><strong>Import your résumé</strong><br />Review the profile Rolewatch drafts.</li>
              <li><strong>Edit your search</strong><br />Confirm the work, location, and pay you want.</li>
              <li><strong>Run your first search</strong><br />Open a match and see the evidence.</li>
            </ol>
          </div>
          <figure className="demo-window" data-demo="setup" aria-label="Rolewatch setup and first search recording">
            <figcaption className="window-bar">
              <span>Rolewatch · Example search</span>
              <button className="pause" type="button" aria-label="Pause walkthrough" title="Pause walkthrough" hidden></button>
            </figcaption>
            <div className="demo-media">
              <picture>
                <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcSet="/landing/dark-phone-poster.webp" />
                <source media="(max-width: 600px)" srcSet="/landing/light-phone-poster.webp" />
                <source media="(prefers-color-scheme: dark)" srcSet="/landing/dark-desktop-poster.webp" />
                <img alt="The Rolewatch résumé import screen" src="/landing/light-desktop-poster.webp" />
              </picture>
              <video muted loop playsInline preload="none" aria-label="Résumé import, search preferences, and the first match in the Rolewatch inbox"></video>
            </div>
          </figure>
        </div>
      </section>
      <section className="demo page-width" aria-labelledby="manage-title">
        <div className="demo-grid reverse">
          <div className="demo-summary">
            <h2 className="section-title" id="manage-title">Manage matches and applications</h2>
            <ol className="demo-steps">
              <li><strong>Review your matches</strong><br />See why a role fits and what to confirm.</li>
              <li><strong>Apply or skip</strong><br />Mark applications and save optional skip reasons.</li>
              <li><strong>Track every stage</strong><br />Update the role as the hiring process moves forward.</li>
            </ol>
          </div>
          <figure className="demo-window" data-demo="management" aria-label="Rolewatch match and application management recording">
            <figcaption className="window-bar">
              <span>Rolewatch · Example workspace</span>
              <button className="pause" type="button" aria-label="Pause walkthrough" title="Pause walkthrough" hidden></button>
            </figcaption>
            <div className="demo-media">
              <picture>
                <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcSet="/landing/management-dark-phone.webp" />
                <source media="(max-width: 600px)" srcSet="/landing/management-light-phone.webp" />
                <source media="(prefers-color-scheme: dark)" srcSet="/landing/management-dark-desktop.webp" />
                <img alt="The Rolewatch job inbox with two example matches" src="/landing/management-light-desktop.webp" />
              </picture>
              <video muted loop playsInline preload="none" aria-label="Skipping a match with a reason, marking a role as applied, and updating the application to Technical interview"></video>
            </div>
          </figure>
        </div>
      </section>
      <section className="engine page-width" aria-labelledby="engine-title">
        <div className="engine-intro">
          <h2 id="engine-title" className="section-title">A deep search built around you</h2>
          <div>
            <p>Rolewatch starts with your résumé and search brief, then uses multi-step deep research to find the work you want. It checks major hiring platforms like Greenhouse, Lever, Ashby, and Workday and follows leads across the open web to find openings buried on company career pages. It searches by meaning, so a good match can surface under a job title you’d never think to type.</p>
            <p>Rolewatch verifies openings at the source, then uses AI to screen and rank them against your experience, location, and pay preferences. The roles that fit you best rise to the top of your inbox.</p>
          </div>
        </div>

        <figure className="engine-flow" aria-label="Your résumé and search brief guide adaptive search. Verified matches go to your inbox, where you can apply or skip. A planned feedback loop uses those decisions to improve future searches.">
          <svg className="flow-edges" viewBox="0 0 1000 390" preserveAspectRatio="none" aria-hidden="true">
            <defs>
              <marker id="flow-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M1 1l5 3-5 3" fill="none" stroke="currentColor" strokeWidth="1.15" strokeLinecap="round" strokeLinejoin="round"/></marker>
            </defs>
            <path className="flow-edge" d="M280 152H379" markerEnd="url(#flow-arrow)"/>
            <path className="flow-edge" d="M620 152H719" markerEnd="url(#flow-arrow)"/>
            <path className="flow-edge" d="M840 220V275" markerEnd="url(#flow-arrow)"/>
            <path className="flow-edge secondary" d="M719 312H530Q500 312 500 282V221" markerEnd="url(#flow-arrow)"/>
            <path className="flow-pulse" pathLength="100" d="M281 152H375"/>
            <path className="flow-pulse pulse-match" pathLength="100" d="M621 152H715"/>
            <path className="flow-pulse pulse-decision" pathLength="100" d="M840 221V271"/>
            <path className="flow-pulse pulse-return" pathLength="100" d="M718 312H530Q500 312 500 282V226"/>
          </svg>

          <div className="flow-node brief-node">
            <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 17h16M8 4v6m8 4v6"/></svg>
            <strong>Your résumé and search brief</strong><small>Experience, location, pay</small>
          </div>
          <div className="flow-node search-node">
            <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m16 16 4 4m-9-12v6m-3-3h6"/></svg>
            <strong>Adaptive search</strong>
            <div className="flow-process"><span>Expand queries</span><span>Follow leads</span><span>Verify</span></div>
          </div>
          <div className="flow-node inbox-node">
            <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12l2.8-7h12.4l2.8 7v7H3zm0 0h5l2 3h4l2-3h5"/></svg>
            <strong>Verified matches</strong><small>Screened and ranked by AI</small>
          </div>
          <div className="flow-node decisions-node">
            <div className="decision-title">
              <svg className="flow-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m2 12 3 3 5-6m5 0 6 6m0-6-6 6"/></svg>
              <strong>Apply or skip</strong>
            </div>
            <small>Feedback on your matches</small>
          </div>
          <div className="flow-return-line" aria-hidden="true">
            <svg viewBox="0 0 23 175" preserveAspectRatio="none">
              <defs><marker id="mobile-return-arrow" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M1 1l5 3-5 3" fill="none" stroke="currentColor" strokeWidth="1.15" strokeLinecap="round" strokeLinejoin="round"/></marker></defs>
              <path className="flow-edge secondary" d="M1 174H12Q22 174 22 164V11Q22 1 12 1H2" markerEnd="url(#mobile-return-arrow)"/>
              <path className="flow-pulse pulse-return" pathLength="100" d="M1 174H12Q22 174 22 164V11Q22 1 12 1H3"/>
            </svg>
          </div>
          <figcaption className="flow-return-label">Feedback for future searches</figcaption>
        </figure>
        <p className="engine-feedback">Rolewatch saves what you apply to and skip. Using those decisions to refine future searches is planned.</p>
      </section>

      <section className="closing page-width" aria-labelledby="closing-title">
        <h2 className="section-title" id="closing-title">Ready to find your next role?</h2>
        <a className="primary" href={destination}>Find my matches</a>
      </section>
    </main>
    <LandingPlayback />
  </div>;
}
