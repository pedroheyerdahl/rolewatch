import type { Metadata } from 'next';
import { notFound } from 'next/navigation';
import { GuideView } from '../../../components/landing-analytics';
import { apiOrigin } from '../../../lib/api-upstream';
import { signupEntryPath } from '../../../lib/auth-mode';
import { guestPreviewEnabled } from '../../../lib/guest-preview';
import { findGuideVisit } from '../../../lib/guides';
import { translator } from '../../../lib/locale';
import { previewMessages } from '../../../lib/preview-messages';
import { campaignQuery, signupEntryParam } from '../../../lib/public-site';
import { getLocale } from '../../../lib/server-locale';
import { PublicInfo } from '../public-info';
import { canOpenWorkspace } from '../public-header';
import { GuestPreview, GuestPreviewFlow, PreviewSignupLink } from './guest-preview';

export async function generateMetadata(): Promise<Metadata> {
  const t = translator(await getLocale(), previewMessages);
  return {
    title: `${t('Preview your matches')} | Rolewatch`,
    description: t(
      'We check every open job in our index against your answers and show you the best fits.',
    ),
    alternates: { canonical: '/preview' },
  };
}

export default async function Preview({ searchParams }: PageProps<'/preview'>) {
  if (!guestPreviewEnabled()) notFound();
  const query = await searchParams;
  const campaign = campaignQuery(query);
  const catalog = await fetch(`${apiOrigin()}/internal/guest-preview`, {
    cache: 'no-store',
    signal: AbortSignal.timeout(5_000),
  })
    .then((response) => (response.ok ? response.json() : null))
    .catch(() => null);
  const guide = findGuideVisit(query[signupEntryParam]);
  const signupHref = signupEntryPath(campaign, guide?.entry ?? 'preview');
  const websiteId = process.env.UMAMI_WEBSITE_ID;
  return (
    <GuestPreviewFlow>
      <PublicInfo campaign={campaign} signupLink={<PreviewSignupLink href={signupHref} />}>
        {guide && websiteId && (
          <GuideView websiteId={websiteId} campaign={campaign.toString()} guide={guide} preview />
        )}
        <GuestPreview
          siteKey={process.env.TURNSTILE_SITE_KEY}
          countries={catalog?.countries ?? {}}
          titleLimit={catalog?.title_limit ?? 5}
          focusLimit={catalog?.focus_limit ?? 8}
          signupHref={signupHref}
          reviewAnswers={query.review === '1'}
          signedIn={await canOpenWorkspace()}
        />
      </PublicInfo>
    </GuestPreviewFlow>
  );
}
