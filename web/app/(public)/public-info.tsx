import Link from 'next/link';
import type { ReactNode } from 'react';
import { landingPaths, withInviteSource } from '../../lib/public-site';
import { LanguagePicker } from '../../components/locale-provider';
import { translate, type Locale } from '../../lib/locale';
import { getLocale } from '../../lib/server-locale';
import { publicMessages } from './public-messages';
import { PublicFooter } from './public-footer';

export async function PublicInfo({
  children,
  source,
  guideLocale,
}: {
  children: ReactNode;
  source?: string;
  guideLocale?: Locale;
}) {
  const locale = guideLocale ?? (await getLocale());
  const t = (text: string) => translate(locale, publicMessages, text);
  return (
    <div className="public-shell public-info">
      <a className="skip-link" href="#public-content">
        {t('Skip to content')}
      </a>
      <header className="public-header">
        <Link className="brand" href={withInviteSource(landingPaths[locale], source)}>
          <span className="brand-mark" aria-hidden="true" />
          Rolewatch
        </Link>
        {!guideLocale && <LanguagePicker />}
      </header>
      <main id="public-content" tabIndex={-1}>
        {children}
      </main>
      <PublicFooter source={source} locale={locale} />
    </div>
  );
}
