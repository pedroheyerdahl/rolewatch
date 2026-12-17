import type { ReactNode } from 'react';
import type { Locale } from '../../lib/locale';
import { getLocale } from '../../lib/server-locale';
import { PublicFooter } from './public-footer';
import { PublicHeader } from './public-header';

export async function PublicInfo({
  children,
  campaign,
  guideLocale,
  languageLinks,
  signupHref,
  signupLink,
}: {
  children: ReactNode;
  campaign: URLSearchParams;
  guideLocale?: Locale;
  languageLinks?: Partial<Record<Locale, string>>;
  signupHref?: string;
  signupLink?: ReactNode;
}) {
  const locale = guideLocale ?? (await getLocale());
  return (
    <div className="public-info">
      <PublicHeader
        locale={locale}
        campaign={campaign}
        languageLinks={languageLinks}
        signupHref={signupHref}
        signupLink={signupLink}
      />
      <main id="public-content" tabIndex={-1}>
        {children}
      </main>
      <PublicFooter campaign={campaign} locale={locale} />
    </div>
  );
}
