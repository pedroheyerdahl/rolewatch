import './styles.css';
import { restoreBrowserPreferences } from '../lib/browser-preferences';
import { siteOrigin, type LandingLocale } from '../lib/public-site';
import type { Metadata } from 'next';
export const siteMetadata: Metadata = {
  metadataBase: new URL(siteOrigin),
  title: 'Rolewatch',
  description: 'A focused inbox for your next role.',
  icons: { icon: '/icon.svg' },
};
export function SiteDocument({
  children,
  lang = 'en',
}: Readonly<{ children: React.ReactNode; lang?: LandingLocale }>) {
  return (
    <html lang={lang} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: restoreBrowserPreferences }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
