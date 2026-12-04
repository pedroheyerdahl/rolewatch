import './styles.css';
import './workspace.css';
import './jobs.css';
import './settings.css';
import './pilot-admin.css';
import { restoreAppearance } from './browser-theme';
import { QueryProvider } from './query-provider';
import type { Metadata } from 'next';
export const metadata: Metadata = {
  title: 'Rolewatch',
  description: 'A focused inbox for your next role.',
  icons: { icon: '/icon.svg' },
};
export default function Layout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: restoreAppearance }} />
      </head>
      <body>
        <QueryProvider>{children}</QueryProvider>
      </body>
    </html>
  );
}
