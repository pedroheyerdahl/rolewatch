import { compiler, RuleType, sanitizer } from 'markdown-to-jsx/react';
import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import { readGuideTopics } from '../../../../lib/guides';
import {
  encodeJsonLd,
  guidesPath,
  inviteSource,
  siteOrigin,
  withInviteSource,
} from '../../../../lib/public-site';
import { PublicInfo } from '../../public-info';

type GuidePageProps = {
  params: Promise<{ slug: string }>;
  searchParams: Promise<{ utm_source?: string | string[] }>;
};

const languageLabels: Record<string, string> = {
  es: 'Idioma de la guía',
  'pt-BR': 'Idioma do guia',
};
const headingAnchor = /\s+\{#([a-z0-9]+(?:-[a-z0-9]+)*)\}$/;

export const dynamicParams = false;

export function generateStaticParams() {
  return readGuideTopics().flatMap(({ editions }) => editions.map(({ slug }) => ({ slug })));
}

function findEdition(slug: string) {
  for (const topic of readGuideTopics()) {
    const guide = topic.editions.find((edition) => edition.slug === slug);
    if (guide) return { guide, ...topic };
  }
  notFound();
}

function renderGuideBody(body: string, source?: string) {
  let sectionId: string | undefined;
  return compiler(body, {
    disableFrontmatter: true,
    disableParsingRawHTML: true,
    sanitizer: (url, tag, attribute) => {
      const href = sanitizer(url, tag, attribute);
      if (attribute !== 'href' || !href || (!href.startsWith('/') && !URL.canParse(href))) {
        return href;
      }
      const home = href === '/' || href === siteOrigin || href === `${siteOrigin}/`;
      return withInviteSource(href, source ?? (home ? 'guide' : undefined));
    },
    slugify: (text, defaultSlugify) => headingAnchor.exec(text)?.[1] ?? defaultSlugify(text),
    renderRule(next, node, renderChildren, state) {
      if (node.type === RuleType.heading) {
        sectionId = node.id;
        const last = node.children.at(-1);
        if (last?.type === RuleType.text) last.text = last.text.replace(headingAnchor, '');
      }
      if (node.type !== RuleType.table) return next();

      return (
        <table key={state.key} aria-labelledby={sectionId}>
          <thead>
            <tr>
              {node.header.map((cell, column) => (
                <th key={column} scope="col" style={{ textAlign: node.align[column] ?? undefined }}>
                  {renderChildren(cell)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {node.cells.map((row, index) => (
              <tr key={index}>
                {row.map((cell, column) => {
                  const [label] = cell;
                  const rowHeader =
                    column === 0 &&
                    cell.length === 1 &&
                    label.type === RuleType.textFormatted &&
                    label.tag === 'strong';
                  const Cell = rowHeader ? 'th' : 'td';
                  return (
                    <Cell
                      key={column}
                      scope={rowHeader ? 'row' : undefined}
                      style={{ textAlign: node.align[column] ?? undefined }}
                    >
                      {renderChildren(cell)}
                    </Cell>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      );
    },
  });
}

export async function generateMetadata({ params }: GuidePageProps): Promise<Metadata> {
  const { guide, editions, primary } = findEdition((await params).slug);
  return {
    title: `${guide.title} | Rolewatch`,
    description: guide.description,
    alternates: {
      canonical: guide.path,
      languages: {
        ...Object.fromEntries(editions.map(({ language, path }) => [language, path])),
        'x-default': primary.path,
      },
    },
  };
}

export default async function GuidePage({ params, searchParams }: GuidePageProps) {
  const { guide, editions } = findEdition((await params).slug);
  const source = inviteSource((await searchParams).utm_source);
  const languageLabel = languageLabels[guide.language];
  const dateLabel = new Intl.DateTimeFormat(guide.language, {
    dateStyle: 'long',
    timeZone: 'UTC',
  }).format(new Date(guide.published));

  return (
    <PublicInfo source={source}>
      <div className="guide-languages">
        <Link href={withInviteSource(guidesPath, source)}>All guides</Link>
      </div>
      <article className="guide-article" lang={guide.language}>
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{
            __html: encodeJsonLd({
              '@context': 'https://schema.org',
              '@type': 'Article',
              headline: guide.title,
              description: guide.description,
              inLanguage: guide.language,
              mainEntityOfPage: siteOrigin + guide.path,
              datePublished: guide.published,
              author: { '@type': 'Organization', name: 'Rolewatch', url: siteOrigin },
            }),
          }}
        />
        <header>
          {editions.length > 1 && (
            <nav
              className="guide-languages"
              aria-label={languageLabel ?? 'Guide language'}
              lang={languageLabel ? guide.language : 'en'}
            >
              {editions.map((edition) =>
                edition === guide ? (
                  <span key={edition.slug} aria-current="page" lang={edition.language}>
                    {edition.languageName}
                  </span>
                ) : (
                  <Link
                    key={edition.slug}
                    href={withInviteSource(edition.path, source)}
                    hrefLang={edition.language}
                    lang={edition.language}
                  >
                    {edition.languageName}
                  </Link>
                ),
              )}
            </nav>
          )}
          <h1>{guide.title}</h1>
          <p className="guide-meta">
            Rolewatch · <time dateTime={guide.published}>{dateLabel}</time>
          </p>
        </header>
        <div className="guide-body">{renderGuideBody(guide.body, source)}</div>
      </article>
    </PublicInfo>
  );
}
