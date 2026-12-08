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
import { getLocale } from '../../../../lib/server-locale';
import { readLocale } from '../../../../lib/locale';
import { findGuideEdition } from '../../../../lib/guides';
import {
  campaignPath,
  campaignQuery,
  encodeJsonLd,
  guidesPath,
  landingPaths,
  siteOrigin,
} from '../../../../lib/public-site';
import { PublicInfo } from '../../../(public)/public-info';

type GuidePageProps = {
  params: Promise<{ slug: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
};

const guideLabels: Record<
  string,
  { index: string; signup: string; freeBeta: string; learn: string }
> = {
  en: {
    index: 'All guides',
    signup: 'Find jobs with Rolewatch',
    freeBeta: 'Rolewatch is completely free during the public beta.',
    learn: 'See how Rolewatch works',
  },
  es: {
    index: 'Todas las guías',
    signup: 'Buscar empleos con Rolewatch',
    freeBeta: 'Rolewatch es totalmente gratis durante la beta pública.',
    learn: 'Conoce Rolewatch',
  },
  'pt-BR': {
    index: 'Todos os guias',
    signup: 'Buscar vagas com o Rolewatch',
    freeBeta: 'O Rolewatch é totalmente gratuito durante a beta pública.',
    learn: 'Conheça o Rolewatch',
  },
};
const headingAnchor = /\s+\{#([a-z0-9]+(?:-[a-z0-9]+)*)\}$/;

function findEdition(slug: string) {
  return findGuideEdition(`${guidesPath}/${slug}`) ?? notFound();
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

function renderGuideBody(
  body: string,
  campaign: URLSearchParams,
  signupAction: ReactNode,
  landingHref: string,
) {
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
      return home ? landingHref : campaignPath(href, campaign);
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
  const guideLocale = readLocale(guide.language);
  const locale = guideLocale ?? (await getLocale());
  const labels = guideLabels[guide.language] ?? guideLabels.en;
  const showSignup = pilotEnabled() && openSignupEnabled();
  const websiteId = showSignup ? process.env.UMAMI_WEBSITE_ID : undefined;
  const visit = websiteId ? `${guide.slug}:${randomUUID()}` : undefined;
  const campaign = campaignQuery(await searchParams);
  const landingCampaign = new URLSearchParams({
    utm_source: 'guide',
    ...Object.fromEntries(campaign),
  });
  const landingHref = campaignPath(landingPaths[locale], landingCampaign);
  const signupHref = showSignup ? signupEntryPath(campaign, visit) : undefined;
  const signupAction = signupHref ? (
    <div className="guide-signup">
      <Link href={signupHref} prefetch={false} className="button-link">
        {labels.signup}
      </Link>
      <small>{labels.freeBeta}</small>
    </div>
  ) : null;
  const dateLabel = new Intl.DateTimeFormat(guide.language, {
    dateStyle: 'long',
    timeZone: 'UTC',
  }).format(new Date(guide.published));

  return (
    <PublicInfo
      campaign={campaign}
      guideLocale={locale}
      languageLinks={Object.fromEntries(
        editions.map((edition) => [edition.language, campaignPath(edition.path, campaign)]),
      )}
      signupHref={signupHref}
    >
      {visit && websiteId && (
        <GuideView
          websiteId={websiteId}
          campaign={campaign.toString()}
          guide={{ entry: visit, path: guide.path }}
        />
      )}
      <Link className="guide-index-link" href={campaignPath(guidesPath, campaign)}>
        {labels.index}
      </Link>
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
          <h1>{guide.title}</h1>
          <p className="guide-meta">
            Rolewatch · <time dateTime={guide.published}>{dateLabel}</time>
          </p>
        </header>
        <div className="guide-body">
          {renderGuideBody(guide.body, campaign, signupAction, landingHref)}
          {signupAction ?? (
            <p>
              <Link href={landingHref}>{labels.learn}</Link>
            </p>
          )}
        </div>
      </article>
    </PublicInfo>
  );
}
