import { getSignInUrl, getSignUpUrl } from '@workos-inc/authkit-nextjs';
import { redirect, notFound } from 'next/navigation';
import type { NextRequest } from 'next/server';
import { pilotCallback, pilotEnabled } from '../../../auth-mode';

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const mode = request.nextUrl.searchParams.get('mode');
  // Invitation emails, including those already sent, use this URL.
  if (mode === 'sign-up') redirect('/sign-in?mode=sign-up');
  const authUrl = mode === 'invite' ? getSignUpUrl : getSignInUrl;
  redirect(await authUrl({ redirectUri: pilotCallback().href }));
}
