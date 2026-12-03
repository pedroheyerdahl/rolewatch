import './styles.css';
import { restoreAppearance } from './browser-theme';
import { QueryProvider } from './query-provider';
import type { Metadata } from 'next';
export const metadata: Metadata = {
  title: 'Rolewatch',
  description: 'A focused inbox for your next role.',
  icons: { icon: '/icon.svg' },
};
export default function Layout({ children }: Readonly<{children:React.ReactNode}>) { return <html lang="en" suppressHydrationWarning>
    <head>
      <script dangerouslySetInnerHTML={{ __html: restoreAppearance }} />
      <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,400..700&family=DM+Sans:wght@400;500;600;700&display=swap" />
    </head>
    <body><QueryProvider>{children}</QueryProvider></body>
  </html>; }
