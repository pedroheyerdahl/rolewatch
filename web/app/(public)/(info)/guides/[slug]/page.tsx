import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import {
  encodeJsonLd,
  guideLanguages,
  inviteSource,
  remoteJobGuidePaths,
  siteOrigin,
  withInviteSource,
} from '../../../../../lib/public-site';
import { guideCopy, guideDate, jobExamples } from './content';

type GuidePageProps = {
  params: Promise<{ slug: string }>;
  searchParams: Promise<{ utm_source?: string | string[] }>;
};

export const dynamicParams = false;

export function generateStaticParams() {
  return Object.values(remoteJobGuidePaths).map((path) => ({
    slug: path.slice('/guides/'.length),
  }));
}

function languageForSlug(slug: string) {
  return (
    guideLanguages.find((language) => remoteJobGuidePaths[language] === `/guides/${slug}`) ??
    notFound()
  );
}

export async function generateMetadata({ params }: GuidePageProps): Promise<Metadata> {
  const language = languageForSlug((await params).slug);
  const guide = guideCopy[language];
  return {
    title: `${guide.title} | Rolewatch`,
    description: guide.description,
    alternates: {
      canonical: remoteJobGuidePaths[language],
      languages: { ...remoteJobGuidePaths, 'x-default': remoteJobGuidePaths.en },
    },
  };
}

export default async function RemoteJobGuide({ params, searchParams }: GuidePageProps) {
  const language = languageForSlug((await params).slug);
  const guide = guideCopy[language];
  const source = inviteSource((await searchParams).utm_source);

  return (
    <article className="remote-job-guide" lang={language}>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{
          __html: encodeJsonLd({
            '@context': 'https://schema.org',
            '@type': 'Article',
            headline: guide.title,
            description: guide.description,
            inLanguage: language,
            mainEntityOfPage: siteOrigin + remoteJobGuidePaths[language],
            datePublished: guideDate,
            author: { '@type': 'Organization', name: 'Rolewatch', url: siteOrigin },
          }),
        }}
      />
      <header>
        <nav className="guide-languages" aria-label={guide.languageLabel}>
          {guideLanguages.map((locale) =>
            locale === language ? (
              <span key={locale} aria-current="page">
                {guideCopy[locale].language}
              </span>
            ) : (
              <Link
                key={locale}
                href={withInviteSource(remoteJobGuidePaths[locale], source)}
                hrefLang={locale}
                lang={locale}
              >
                {guideCopy[locale].language}
              </Link>
            ),
          )}
        </nav>
        <h1>{guide.title}</h1>
        <p className="guide-meta">
          Rolewatch · <time dateTime={guideDate}>{guide.dateLabel}</time>
        </p>
      </header>
      <p>{guide.intro}</p>

      <section aria-labelledby="location-examples">
        <h2 id="location-examples">{guide.examplesTitle}</h2>
        <table aria-labelledby="location-examples">
          <thead>
            <tr>
              <th scope="col">{guide.labelHeading}</th>
              <th scope="col">{guide.evidenceHeading}</th>
            </tr>
          </thead>
          <tbody>
            {jobExamples.map(({ scope, employer, role, url }, index) => (
              <tr key={scope}>
                <th scope="row" lang="en">
                  {scope}
                </th>
                <td>
                  {guide.examples[index]}{' '}
                  <a href={url} lang="en">
                    {employer}: {role}
                  </a>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="guide-meta">{guide.examplesNote}</p>
      </section>

      <section aria-labelledby="before-applying">
        <h2 id="before-applying">{guide.checklistTitle}</h2>
        <p>{guide.checklistIntro}</p>
        {guide.checks.map(({ title, detail }) => (
          <p key={title}>
            <strong>{title}.</strong> {detail}
          </p>
        ))}
      </section>

      <section aria-labelledby="search-remote">
        <h2 id="search-remote">{guide.searchTitle}</h2>
        <p>{guide.search}</p>
        <p>
          {guide.product}{' '}
          <Link href={withInviteSource('/', source ?? 'guide')}>{guide.productLink}</Link>.
        </p>
      </section>
    </article>
  );
}
