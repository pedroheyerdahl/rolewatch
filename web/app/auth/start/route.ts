import { getSignInUrl, getSignUpUrl } from '@workos-inc/authkit-nextjs';
import { redirect, notFound } from 'next/navigation';
import type { NextRequest } from 'next/server';
import { pilotCallback, pilotEnabled } from '../../../auth-mode';

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const mode = request.nextUrl.searchParams.get('mode');
  // Keep the emailed URL stable for existing invites and safe send retries.
  if (mode === 'sign-up') redirect('/sign-in?mode=invite');
  const authUrl = mode === 'invite' ? getSignUpUrl : getSignInUrl;
  redirect(await authUrl({ redirectUri: pilotCallback().href }));
}
