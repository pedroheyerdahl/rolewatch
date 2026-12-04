import { getWorkOS, saveSession } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import { apiOrigin } from '../../../api-upstream';
import { authState, authVerifierCookie, pilotCallback, pilotEnabled } from '../../../auth-mode';

const admissionProblems: Record<number, string> = { 403: 'invite', 409: 'full', 423: 'blocked' };

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const callback = pilotCallback();
  const params = request.nextUrl.searchParams;
  const transaction = authState.exec(params.get('state') ?? '');
  const [state, flow, mode] = transaction ?? [];
  const cookie = state ? authVerifierCookie(state, callback) : null;
  const finish = (path: string) => {
    const response = NextResponse.redirect(new URL(path, callback), {
      headers: { 'Cache-Control': 'no-store' },
    });
    if (cookie) response.cookies.set({ ...cookie, value: '', expires: new Date(0) });
    return response;
  };
  const failed = '/sign-in?problem=session';
  const code = params.get('code');
  const codeVerifier = cookie && request.cookies.get(cookie.name)?.value;
  if (!codeVerifier || !code) return finish(failed);

  // WorkOS errors can include secrets. A failed direct exchange can restart
  // through hosted AuthKit, which handles challenges before returning a code.
  const session = await getWorkOS()
    .userManagement.authenticateWithCode({ code, codeVerifier })
    .catch(() => null);
  if (!session?.accessToken || !session.refreshToken) {
    if (flow !== 'social') return finish(failed);
    return finish(mode === 'sign-in' ? '/auth/start' : `/auth/start?mode=${mode}`);
  }

  const { accessToken, refreshToken, user, impersonator, authenticationMethod } = session;
  try {
    const admission = await fetch(`${apiOrigin()}/api/session`, {
      headers: { authorization: `Bearer ${accessToken}` },
      cache: 'no-store',
      signal: AbortSignal.timeout(10000),
    });
    if (!admission.ok) {
      return finish(`/sign-in?problem=${admissionProblems[admission.status] ?? 'session'}`);
    }
    await saveSession(
      { accessToken, refreshToken, user, impersonator, authenticationMethod },
      callback.href,
    );
    return finish('/app');
  } catch {
    return finish(failed);
  }
}
