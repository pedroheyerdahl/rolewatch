import './styles.css';
import '../components/workspace.css';
import '../components/jobs.css';
import '../components/settings.css';
import '../components/pilot-admin.css';
import '../components/stats.css';
import { restoreBrowserPreferences } from '../lib/browser-preferences';
import { siteOrigin } from '../lib/public-site';
import { QueryProvider } from '../components/query-provider';
import type { Metadata } from 'next';
export const metadata: Metadata = {
  metadataBase: new URL(siteOrigin),
  title: 'Rolewatch',
  description: 'A focused inbox for your next role.',
  icons: { icon: '/icon.svg' },
};
export default function Layout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: restoreBrowserPreferences }} />
      </head>
      <body>
        <QueryProvider>{children}</QueryProvider>
      </body>
    </html>
  );
}
