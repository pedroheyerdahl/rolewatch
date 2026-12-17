import { withAuth } from '@workos-inc/authkit-nextjs';
import { cookies } from 'next/headers';
import Link from 'next/link';
import { cache, type ReactNode } from 'react';
import { LandingLink } from '../../components/landing-analytics';
import { LanguageMenu } from '../../components/locale-provider';
import {
  openSignupEnabled,
  pilotEnabled,
  signupEntryPath,
  workosSessionCookieName,
} from '../../lib/auth-mode';
import { translator, type Locale } from '../../lib/locale';
import { campaignPath, landingPaths } from '../../lib/public-site';
import { publicMessages } from './public-messages';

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
  signupLink,
  trackSignup = false,
}: {
  locale: Locale;
  campaign: URLSearchParams;
  languageLinks?: Partial<Record<Locale, string>>;
  signupHref?: string;
  signupLink?: ReactNode;
  trackSignup?: boolean;
}) {
  const t = translator(locale, publicMessages);
  const openWorkspace = await canOpenWorkspace();
  return (
    <>
      <a className="skip-link" href="#public-content">
        {t('Skip to content')}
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
          <nav className="auth-links" aria-label={t('Account')}>
            {openWorkspace ? (
              <LandingLink href="/inbox">{t('Open workspace')}</LandingLink>
            ) : (
              <>
                <LandingLink href={campaignPath('/sign-in', campaign)}>{t('Sign in')}</LandingLink>
                {openSignupEnabled() &&
                  (signupLink ?? (
                    <LandingLink
                      href={signupHref}
                      event={trackSignup ? 'signup-cta-clicked' : undefined}
                    >
                      {t('Sign up')}
                    </LandingLink>
                  ))}
              </>
            )}
          </nav>
          <LanguageMenu links={languageLinks} />
        </div>
      </header>
    </>
  );
}
