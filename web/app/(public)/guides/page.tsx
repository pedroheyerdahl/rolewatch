import type { Metadata } from 'next';
import Link from 'next/link';
import { readGuideTopics } from '../../../lib/guides';
import { guidesPath, inviteSource, withInviteSource } from '../../../lib/public-site';
import { getLocale } from '../../../lib/server-locale';
import { translator } from '../../../lib/locale';
import { publicMessages } from '../public-messages';
import { PublicInfo } from '../public-info';

export async function generateMetadata(): Promise<Metadata> {
  const locale = await getLocale();
  return {
    title: `${translator(locale, publicMessages)('Guides')} | Rolewatch`,
    description: {
      en: 'Practical guides for finding jobs you can do from where you live.',
      'pt-BR': 'Guias práticos para encontrar vagas que você pode fazer de onde mora.',
      es: 'Guías prácticas para encontrar empleos que puedes hacer desde donde vives.',
    }[locale],
    alternates: { canonical: guidesPath },
  };
}

export default async function GuidesIndex({
  searchParams,
}: {
  searchParams: Promise<{ utm_source?: string | string[] }>;
}) {
  const locale = await getLocale();
  const source = inviteSource((await searchParams).utm_source);
  const editions = readGuideTopics().flatMap((topic) =>
    topic.editions.filter((edition) => edition.language === locale),
  );

  return (
    <PublicInfo source={source}>
      <h1>{translator(locale, publicMessages)('Guides')}</h1>
      {editions.map((edition) => (
        <section key={edition.slug} aria-labelledby={edition.slug}>
          <h2 id={edition.slug} lang={edition.language}>
            <Link href={withInviteSource(edition.path, source)} hrefLang={edition.language}>
              {edition.title}
            </Link>
          </h2>
          <p lang={edition.language}>{edition.description}</p>
        </section>
      ))}
    </PublicInfo>
  );
}
