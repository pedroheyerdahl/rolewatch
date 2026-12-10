import './styles.css';
import '../components/product-feedback.css';
import { LocaleProvider } from '../components/locale-provider';
import { restoreBrowserPreferences } from '../lib/browser-preferences';
import type { Locale } from '../lib/locale';
import { getLocale } from '../lib/server-locale';
import { siteOrigin } from '../lib/public-site';
import type { Metadata } from 'next';
export const siteMetadata: Metadata = {
  metadataBase: new URL(siteOrigin),
  title: 'Rolewatch',
  description: 'A focused inbox for your next role.',
  icons: { icon: '/icon.svg' },
};
export async function SiteDocument({
  children,
  lang,
}: Readonly<{ children: React.ReactNode; lang?: Locale }>) {
  const locale = lang ?? (await getLocale());
  return (
    <html lang={locale} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: restoreBrowserPreferences }} />
      </head>
      <body>
        <LocaleProvider locale={locale}>{children}</LocaleProvider>
      </body>
    </html>
  );
}
