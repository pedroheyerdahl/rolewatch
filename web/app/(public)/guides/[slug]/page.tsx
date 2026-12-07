import { compiler, RuleType, sanitizer } from 'markdown-to-jsx/react';
import type { Metadata } from 'next';
import Link from 'next/link';
import { notFound } from 'next/navigation';
import { randomUUID } from 'node:crypto';
import {
  Children,
  cloneElement,
  Fragment,
  isValidElement,
  type ComponentProps,
  type ReactNode,
} from 'react';
import { GuideView } from '../../../../components/landing-analytics';
import { openSignupEnabled, pilotEnabled, signupEntryPath } from '../../../../lib/auth-mode';
import { readGuideTopics } from '../../../../lib/guides';
import {
  campaignQuery,
  encodeJsonLd,
  guidesPath,
  inviteSource,
  siteOrigin,
  withInviteSource,
} from '../../../../lib/public-site';
import { PublicInfo } from '../../public-info';

type GuidePageProps = {
  params: Promise<{ slug: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
};

const guideLabels: Record<
  string,
  { index: string; language: string; signup: string; note: string; learn: string }
> = {
  en: {
    index: 'All guides',
    language: 'Guide language',
    signup: 'Find jobs with Rolewatch',
    note: 'Signup and the app are in English.',
    learn: 'See how Rolewatch works',
  },
  es: {
    index: 'Todas las guías',
    language: 'Idioma de la guía',
    signup: 'Buscar empleos con Rolewatch',
    note: 'El registro y la aplicación están en inglés.',
    learn: 'Conoce Rolewatch',
  },
  'pt-BR': {
    index: 'Todos os guias',
    language: 'Idioma do guia',
    signup: 'Buscar vagas com o Rolewatch',
    note: 'Cadastro e ferramenta em inglês.',
    learn: 'Conheça o Rolewatch',
  },
};
const headingAnchor = /\s+\{#([a-z0-9]+(?:-[a-z0-9]+)*)\}$/;

function findEdition(slug: string) {
  for (const topic of readGuideTopics()) {
    const guide = topic.editions.find((edition) => edition.slug === slug);
    if (guide) return { guide, ...topic };
  }
  notFound();
}

function GuideTableRow({ children }: ComponentProps<'tr'>) {
  const cells = Children.toArray(children);
  const first = cells[0];
  if (isValidElement<ComponentProps<'td'>>(first) && first.type === 'td') {
    const label = Children.toArray(first.props.children);
    if (label.length === 1 && isValidElement(label[0]) && label[0].type === 'strong') {
      cells[0] = <th {...first.props} key={first.key} scope="row" />;
    }
  }
  return <tr>{cells}</tr>;
}

function renderGuideBody(body: string, source: string | undefined, signupAction: ReactNode) {
  let sectionId: string | undefined;
  let afterIntroduction = signupAction;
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
    overrides: { tr: GuideTableRow, th: { props: { scope: 'col' } } },
    renderRule(next, node, _renderChildren, { key }) {
      if (node.type === RuleType.heading) {
        sectionId = node.id;
        const last = node.children.at(-1);
        if (last?.type === RuleType.text) last.text = last.text.replace(headingAnchor, '');
      }
      const rendered = next();
      if (node.type === RuleType.paragraph && afterIntroduction) {
        const action = afterIntroduction;
        afterIntroduction = null;
        return (
          <Fragment key={key}>
            {rendered}
            {action}
          </Fragment>
        );
      }
      return node.type === RuleType.table && isValidElement<ComponentProps<'table'>>(rendered)
        ? cloneElement(rendered, { 'aria-labelledby': sectionId })
        : rendered;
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
  const paramsQuery = await searchParams;
  const source = inviteSource(paramsQuery.utm_source);
  const labels = guideLabels[guide.language] ?? guideLabels.en;
  const showSignup = pilotEnabled() && openSignupEnabled();
  const websiteId = showSignup ? process.env.UMAMI_WEBSITE_ID : undefined;
  const visit = websiteId ? `${guide.slug}:${randomUUID()}` : undefined;
  const campaign = campaignQuery(paramsQuery);
  const signupAction = showSignup ? (
    <div className="guide-signup">
      <Link href={signupEntryPath(campaign, visit)} prefetch={false} className="button-link">
        {labels.signup}
      </Link>
      <small>{labels.note}</small>
    </div>
  ) : null;
  const dateLabel = new Intl.DateTimeFormat(guide.language, {
    dateStyle: 'long',
    timeZone: 'UTC',
  }).format(new Date(guide.published));

  return (
    <PublicInfo source={source}>
      {visit && websiteId && (
        <GuideView
          websiteId={websiteId}
          campaign={campaign.toString()}
          guide={{ entry: visit, path: guide.path }}
        />
      )}
      <div className="guide-languages">
        <Link href={withInviteSource(guidesPath, source)}>{labels.index}</Link>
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
              aria-label={labels.language}
              lang={guideLabels[guide.language] ? guide.language : 'en'}
            >
              {editions.map((edition) =>
                edition === guide ? (
                  <span key={edition.slug} aria-current="page" lang={edition.language}>
                    {edition.languageName}
                  </span>
                ) : (
                  <Link
                    key={edition.slug}
                    href={campaign.size ? `${edition.path}?${campaign}` : edition.path}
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
        <div className="guide-body">
          {renderGuideBody(guide.body, source, signupAction)}
          {signupAction ?? (
            <p>
              <Link href={withInviteSource('/', source ?? 'guide')}>{labels.learn}</Link>
            </p>
          )}
        </div>
      </article>
    </PublicInfo>
  );
}
