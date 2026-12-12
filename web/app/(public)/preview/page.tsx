import type { Metadata } from 'next';
import { notFound } from 'next/navigation';
import { apiOrigin } from '../../../lib/api-upstream';
import { signupEntryPath } from '../../../lib/auth-mode';
import { guestPreviewEnabled, legacyGuestFocusLimit } from '../../../lib/guest-preview';
import { translator } from '../../../lib/locale';
import { previewMessages } from '../../../lib/preview-messages';
import { campaignQuery } from '../../../lib/public-site';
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
  const campaign = campaignQuery(await searchParams);
  const options = {
    cache: 'no-store',
    signal: AbortSignal.timeout(5_000),
  } as const;
  const catalog = await fetch(`${apiOrigin()}/internal/guest-preview`, options)
    .then(async (response) => {
      if (response.ok) return response.json();
      // An older API serves the shared country list and accepts one focus area.
      if (response.status === 405) {
        const legacy = await fetch(`${apiOrigin()}/api/countries`, options);
        if (legacy.ok) return legacy.json();
      }
      return null;
    })
    .catch(() => null);
  const signupHref = signupEntryPath(campaign, 'preview');
  return (
    <PublicInfo campaign={campaign} signupHref={signupHref}>
      <GuestPreview
        siteKey={process.env.TURNSTILE_SITE_KEY}
        countries={catalog?.countries ?? {}}
        titleLimit={catalog?.title_limit ?? 5}
        focusLimit={catalog?.focus_limit ?? legacyGuestFocusLimit}
        legacyFocusLimit={legacyGuestFocusLimit}
        signupHref={signupHref}
      />
    </PublicInfo>
  );
}
