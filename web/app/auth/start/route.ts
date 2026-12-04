import { getSignInUrl, getSignUpUrl } from '@workos-inc/authkit-nextjs';
import { redirect, notFound } from 'next/navigation';
import type { NextRequest } from 'next/server';
import { pilotCallback, pilotEnabled } from '../../../auth-mode';

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const authUrl =
    request.nextUrl.searchParams.get('mode') === 'sign-up' ? getSignUpUrl : getSignInUrl;
  redirect(await authUrl({ redirectUri: pilotCallback().href }));
}
