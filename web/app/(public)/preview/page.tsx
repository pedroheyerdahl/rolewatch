import type { Metadata } from 'next';
import { notFound } from 'next/navigation';
import { apiOrigin } from '../../../lib/api-upstream';
import { signupEntryPath } from '../../../lib/auth-mode';
import { guestPreviewEnabled } from '../../../lib/guest-preview';
import { translator } from '../../../lib/locale';
import { previewMessages } from '../../../lib/preview-messages';
import { campaignQuery, parseGuideSignupEntry, signupEntryParam } from '../../../lib/public-site';
import { getLocale } from '../../../lib/server-locale';
import { PublicInfo } from '../public-info';
import { GuestPreview } from './guest-preview';

export async function generateMetadata(): Promise<Metadata> {
  const t = translator(await getLocale(), previewMessages);
  return {
    title: `${t('Preview your matches')} | Rolewatch`,
    description: t(
      'We check every open job in our index against your answers and show you the best fits.',
    ),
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
  const entry = parseGuideSignupEntry(query[signupEntryParam]);
  const signupHref = signupEntryPath(campaign, entry?.entry ?? 'preview');
  return (
    <PublicInfo campaign={campaign} signupHref={signupHref}>
      <GuestPreview
        siteKey={process.env.TURNSTILE_SITE_KEY}
        countries={catalog?.countries ?? {}}
        titleLimit={catalog?.title_limit ?? 5}
        focusLimit={catalog?.focus_limit ?? 8}
        signupHref={signupHref}
      />
    </PublicInfo>
  );
}
