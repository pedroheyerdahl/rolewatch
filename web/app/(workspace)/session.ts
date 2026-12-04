import { withAuth } from '@workos-inc/authkit-nextjs';
import { redirect } from 'next/navigation';
import { cache } from 'react';
import { apiOrigin } from '../../lib/api-upstream';
import { pilotEnabled } from '../../lib/auth-mode';

export const workspaceSession = cache(async () => {
  const session = pilotEnabled() ? await withAuth() : null;
  if (!session?.accessToken) return { user: session?.user, canAdmin: false };

  const access = await fetch(`${apiOrigin()}/api/session/access`, {
    headers: { authorization: `Bearer ${session.accessToken}` },
    cache: 'no-store',
    signal: AbortSignal.timeout(5_000),
  }).catch(() => null);
  if (access?.status === 423) redirect('/sign-in?problem=blocked');
  return { user: session.user, canAdmin: !!access?.ok && (await access.json()).is_admin === true };
});
