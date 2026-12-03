import { getSignInUrl } from '@workos-inc/authkit-nextjs';
import { redirect, notFound } from 'next/navigation';
import { pilotCallback, pilotEnabled } from '../../../auth-mode';

export async function GET() {
  if (!pilotEnabled()) notFound();
  redirect(await getSignInUrl({ redirectUri: pilotCallback().href, returnTo: '/app' }));
}
