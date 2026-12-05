import Link from 'next/link';
import type { ReactNode } from 'react';
import { withInviteSource } from '../../lib/public-site';
import { PublicFooter } from './public-footer';

export function PublicInfo({ children, source }: { children: ReactNode; source?: string }) {
  return (
    <div className="public-shell public-info">
      <a className="skip-link" href="#public-content">
        Skip to content
      </a>
      <header className="public-header">
        <Link className="brand" href={withInviteSource('/', source)}>
          <span className="brand-mark" aria-hidden="true" />
          Rolewatch
        </Link>
      </header>
      <main id="public-content" tabIndex={-1}>
        {children}
      </main>
      <PublicFooter source={source} />
    </div>
  );
}
