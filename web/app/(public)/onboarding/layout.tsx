import Link from 'next/link';
import type { ReactNode } from 'react';
import '../sign-in/sign-in.css';
import './onboarding.css';

export const dynamic = 'force-dynamic';
export const metadata = { title: 'Set up your search | Rolewatch', robots: { index: false } };

export default function OnboardingLayout({ children }: { children: ReactNode }) {
  return (
    <div className="public-shell onboarding-shell">
      <a className="skip-link" href="#public-content">
        Skip to content
      </a>
      <header className="public-header">
        <Link className="brand" href="/">
          <span className="brand-mark" aria-hidden="true" />
          Rolewatch
        </Link>
      </header>
      <main id="public-content" className="sign-in" tabIndex={-1}>
        <div className="sign-in-panel">{children}</div>
      </main>
    </div>
  );
}
