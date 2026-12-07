import './styles.css';
import '../components/product-feedback.css';
import { LocaleProvider } from '../components/locale-provider';
import { BetaFeedback } from '../components/product-feedback';
import { openSignupEnabled, pilotEnabled } from '../lib/auth-mode';
import { betaNoticeCookie, restoreBrowserPreferences } from '../lib/browser-preferences';
import { getLocale } from '../lib/server-locale';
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
  lang,
}: Readonly<{ children: React.ReactNode; lang?: LandingLocale }>) {
  const dismissed = (await cookies()).get(betaNoticeCookie)?.value === '1';
  const locale = lang ?? (await getLocale());
  return (
    <html lang={locale} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: restoreBrowserPreferences }} />
      </head>
      <body>
        <LocaleProvider locale={locale}>
          <BetaFeedback
            inviteOnly={pilotEnabled() && !openSignupEnabled()}
            initiallyDismissed={dismissed}
          >
            {children}
          </BetaFeedback>
        </LocaleProvider>
      </body>
    </html>
  );
}
