import './styles.css';
import '../components/product-feedback.css';
import { BetaFeedback } from '../components/product-feedback';
import { openSignupEnabled, pilotEnabled } from '../lib/auth-mode';
import { betaNoticeCookie, restoreBrowserPreferences } from '../lib/browser-preferences';
import { siteOrigin, type LandingLocale } from '../lib/public-site';
import type { Metadata } from 'next';
import { cookies } from 'next/headers';
export const siteMetadata: Metadata = {
  metadataBase: new URL(siteOrigin),
  title: 'Rolewatch',
  description: 'A focused inbox for your next role.',
  icons: { icon: '/icon.svg' },
};
export async function SiteDocument({
  children,
  lang = 'en',
}: Readonly<{ children: React.ReactNode; lang?: LandingLocale }>) {
  const dismissed = (await cookies()).get(betaNoticeCookie)?.value === '1';
  return (
    <html lang={lang} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: restoreBrowserPreferences }} />
      </head>
      <body>
        <BetaFeedback
          locale={lang}
          inviteOnly={pilotEnabled() && !openSignupEnabled()}
          initiallyDismissed={dismissed}
        >
          {children}
        </BetaFeedback>
      </body>
    </html>
  );
}
