import type { Metadata } from 'next';
import Link from 'next/link';
import { readGuideTopics } from '../../../lib/guides';
import { guidesPath, inviteSource, withInviteSource } from '../../../lib/public-site';
import { PublicInfo } from '../public-info';

export const metadata: Metadata = {
  title: 'Guides | Rolewatch',
  description: 'Practical guides for finding jobs you can do from where you live.',
  alternates: { canonical: guidesPath },
};

export default async function GuidesIndex({
  searchParams,
}: {
  searchParams: Promise<{ utm_source?: string | string[] }>;
}) {
  const source = inviteSource((await searchParams).utm_source);

  return (
    <PublicInfo source={source}>
      <h1>Guides</h1>
      {readGuideTopics().map(({ primary, editions }) => (
        <section key={primary.slug} aria-labelledby={primary.slug}>
          <h2 id={primary.slug} lang={primary.language}>
            <Link href={withInviteSource(primary.path, source)} hrefLang={primary.language}>
              {primary.title}
            </Link>
          </h2>
          <p lang={primary.language}>{primary.description}</p>
          {editions.length > 1 && (
            <div className="guide-languages">
              {editions
                .filter((edition) => edition !== primary)
                .map((edition) => (
                  <Link
                    key={edition.slug}
                    href={withInviteSource(edition.path, source)}
                    hrefLang={edition.language}
                    lang={edition.language}
                    title={edition.title}
                  >
                    {edition.languageName}
                  </Link>
                ))}
            </div>
          )}
        </section>
      ))}
    </PublicInfo>
  );
}
