import Link from 'next/link';
import type { ReactNode } from 'react';
import { PublicFooter } from '../public-footer';

export default function PublicInfoLayout({ children }: { children: ReactNode }) {
  return (
    <div className="public-shell public-info">
      <a className="skip-link" href="#public-content">
        Skip to content
      </a>
      <header className="public-header">
        <Link className="brand" href="/">
          <span className="brand-mark" aria-hidden="true" />
          Rolewatch
        </Link>
      </header>
      <main id="public-content" tabIndex={-1}>
        {children}
      </main>
      <PublicFooter />
    </div>
  );
}
