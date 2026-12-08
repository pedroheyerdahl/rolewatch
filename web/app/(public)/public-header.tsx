import { withAuth } from '@workos-inc/authkit-nextjs';
import { cookies } from 'next/headers';
import Link from 'next/link';
import { cache } from 'react';
import { LandingLink } from '../../components/landing-analytics';
import { LanguageMenu } from '../../components/locale-provider';
import {
  openSignupEnabled,
  pilotEnabled,
  signupEntryPath,
  workosSessionCookieName,
} from '../../lib/auth-mode';
import type { Locale } from '../../lib/locale';
import { campaignPath, landingPaths } from '../../lib/public-site';
import { landingCopy } from './landing-copy';

export const canOpenWorkspace = cache(async () => {
  if (!pilotEnabled()) return true;
  // Public requests without a session cookie skip AuthKit in the proxy.
  return (await cookies()).has(workosSessionCookieName) && Boolean((await withAuth()).user);
});

export async function PublicHeader({
  locale,
  campaign,
  languageLinks,
  signupHref = signupEntryPath(campaign),
  trackSignup = false,
}: {
  locale: Locale;
  campaign: URLSearchParams;
  languageLinks?: Partial<Record<Locale, string>>;
  signupHref?: string;
  trackSignup?: boolean;
}) {
  const copy = landingCopy[locale];
  const openWorkspace = await canOpenWorkspace();
  return (
    <>
      <a className="skip-link" href="#public-content">
        {copy.skipLink}
      </a>
      <header className="public-header page-width">
        <Link
          className="brand"
          href={campaignPath(landingPaths[locale], campaign)}
          prefetch={false}
        >
          <span className="brand-mark" aria-hidden="true" />
          Rolewatch
        </Link>
        <div className="public-header-actions">
          <nav className="auth-links" aria-label={copy.account}>
            {openWorkspace ? (
              <LandingLink href="/inbox">{copy.workspace}</LandingLink>
            ) : (
              <>
                <Link href={campaignPath('/sign-in', campaign)}>{copy.signIn}</Link>
                {openSignupEnabled() && (
                  <LandingLink
                    href={signupHref}
                    event={trackSignup ? 'signup-cta-clicked' : undefined}
                  >
                    {copy.signUp}
                  </LandingLink>
                )}
              </>
            )}
          </nav>
          <LanguageMenu links={languageLinks} />
        </div>
      </header>
    </>
  );
}
