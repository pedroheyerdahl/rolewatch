import { getWorkOS, saveSession } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import { apiOrigin } from '../../../lib/api-upstream';
import { authState, authVerifierCookie, pilotCallback, pilotEnabled } from '../../../lib/auth-mode';

const admissionProblems: Record<number, string> = { 403: 'invite', 409: 'full', 423: 'blocked' };
const noStore = { 'Cache-Control': 'no-store' };

function relayToSignInTab(popup: string) {
  // The callback in the chooser only relays the result. The sign-in tab decides
  // whether the attempt is still active before it asks the server to exchange it.
  const content = `<!doctype html><html lang="en"><meta charset="utf-8">
    <title>Continue to Rolewatch</title>
    <p>Return to the original Rolewatch tab to finish signing in.</p>
    <a href="/sign-in">Back to Rolewatch</a>
    <script>
      const channel = new BroadcastChannel(${JSON.stringify(`rolewatch-auth-${popup}`)});
      channel.onmessage = ({ data }) => {
        if (data === null) window.close();
        else if (typeof data === 'string' && data.startsWith('/auth/start?')) location.replace(data);
      };
      const query = new URLSearchParams(location.search);
      channel.postMessage(new URLSearchParams({ state: query.get('state'), code: query.get('code') ?? '' }).toString());
    </script></html>`;
  return new NextResponse(content, {
    headers: {
      ...noStore,
      'Content-Type': 'text/html; charset=utf-8',
      'Referrer-Policy': 'no-referrer',
    },
  });
}

async function handleCallback(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const callback = pilotCallback();
  const fromSignInTab = request.method === 'POST';
  const params = fromSignInTab
    ? new URLSearchParams(await request.text())
    : request.nextUrl.searchParams;
  const transaction = authState.exec(params.get('state') ?? '');
  const [state, flow, mode, popup] = transaction ?? [];
  const cookie = state ? authVerifierCookie(state, callback) : null;
  const codeVerifier = cookie && request.cookies.get(cookie.name)?.value;
  if (fromSignInTab && !popup) return new NextResponse(null, { status: 400, headers: noStore });
  if (popup && codeVerifier && !fromSignInTab) return relayToSignInTab(popup);

  const finish = (path: string, restarting = false) => {
    const destination = new URL(path, callback);
    if (popup && restarting) destination.searchParams.set('popup', popup);
    const response = fromSignInTab
      ? NextResponse.json(
          { path: `${destination.pathname}${destination.search}`, restarting },
          { headers: noStore },
        )
      : NextResponse.redirect(destination, { headers: noStore });
    if (cookie) response.cookies.set({ ...cookie, value: '', expires: new Date(0) });
    return response;
  };
  const failed = '/sign-in?problem=session';
  const code = params.get('code');
  if (!codeVerifier || !code) return finish(failed);

  // WorkOS errors can include secrets. A failed direct exchange can restart
  // through hosted AuthKit, which handles challenges before returning a code.
  const session = await getWorkOS()
    .userManagement.authenticateWithCode({ code, codeVerifier })
    .catch(() => null);
  if (!session?.accessToken || !session.refreshToken) {
    if (flow !== 'social') return finish(failed);
    return finish(mode === 'sign-in' ? '/auth/start' : `/auth/start?mode=${mode}`, true);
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

export { handleCallback as GET, handleCallback as POST };
