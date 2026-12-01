import { handleAuth } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import { apiOrigin } from '../../../api-upstream';
import { pilotCallback, pilotEnabled } from '../../../auth-mode';

class InvitationRequired extends Error {}

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const callback = pilotCallback();
  return handleAuth({
    baseURL: callback.origin,
    returnPathname: '/',
    onSuccess: async ({ accessToken }) => {
      const response = await fetch(`${apiOrigin()}/api/session`, {
        headers: { authorization: `Bearer ${accessToken}` },
        cache: 'no-store',
        signal: AbortSignal.timeout(10000),
      });
      if (response.status === 403) throw new InvitationRequired();
      if (!response.ok) throw new Error('Could not validate the Rolewatch session');
    },
    onError: ({ error }) => NextResponse.redirect(new URL(
      error instanceof InvitationRequired ? '/sign-in?problem=invite' : '/sign-in?problem=session', callback,
    )),
  })(request);
}
