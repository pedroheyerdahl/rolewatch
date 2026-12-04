import { handleAuth } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import { apiOrigin } from '../../../api-upstream';
import { pilotCallback, pilotEnabled } from '../../../auth-mode';

class InvitationRequired extends Error {}
class PilotFull extends Error {}
class WorkspaceBlocked extends Error {}

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const callback = pilotCallback();
  return handleAuth({
    baseURL: callback.origin,
    returnPathname: '/app',
    onSuccess: async ({ accessToken }) => {
      const response = await fetch(`${apiOrigin()}/api/session`, {
        headers: { authorization: `Bearer ${accessToken}` },
        cache: 'no-store',
        signal: AbortSignal.timeout(10000),
      });
      if (response.status === 403) throw new InvitationRequired();
      if (response.status === 409) throw new PilotFull();
      if (response.status === 423) throw new WorkspaceBlocked();
      if (!response.ok) throw new Error('Could not validate the Rolewatch session');
    },
    onError: ({ error }) =>
      NextResponse.redirect(
        new URL(
          error instanceof InvitationRequired
            ? '/sign-in?problem=invite'
            : error instanceof PilotFull
              ? '/sign-in?problem=full'
              : error instanceof WorkspaceBlocked
                ? '/sign-in?problem=blocked'
                : '/sign-in?problem=session',
          callback,
        ),
      ),
  })(request);
}
