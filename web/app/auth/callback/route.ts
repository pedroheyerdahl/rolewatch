import { getWorkOS } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import { completeSignIn } from '../../../lib/complete-sign-in';
import {
  authState,
  hostCookie,
  openSignupEnabled,
  pilotCallback,
  pilotEnabled,
  signupPath,
} from '../../../lib/auth-mode';
import { withPreviewRevision } from '../../../lib/public-site';

const noStore = { 'Cache-Control': 'no-store' };

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const callback = pilotCallback();
  const params = request.nextUrl.searchParams;
  const [state, flow] = authState.exec(params.get('state') ?? '') ?? [];
  const cookie = state ? hostCookie(state, callback) : null;
  const intent = state ? hostCookie(`${state}.preview`, callback) : null;
  const codeVerifier = cookie && request.cookies.get(cookie.name)?.value;
  const revision = intent ? request.cookies.get(intent.name)?.value : undefined;

  function finish(path: string) {
    const response = NextResponse.redirect(new URL(path, callback), { headers: noStore });
    if (cookie) response.cookies.set({ ...cookie, value: '', expires: new Date(0) });
    if (intent) response.cookies.set({ ...intent, value: '', expires: new Date(0) });
    return response;
  }

  const failed = withPreviewRevision('/sign-in?problem=session', revision);
  const code = params.get('code');
  if (!codeVerifier || !code) return finish(failed);

  // Hosted AuthKit can handle challenges that prevent a direct social exchange.
  const session = await getWorkOS()
    .userManagement.authenticateWithCode({ code, codeVerifier })
    .catch(() => null);
  if (!session?.accessToken || !session.refreshToken) {
    return finish(flow === 'social' ? withPreviewRevision('/auth/start', revision) : failed);
  }

  const { problem, destination } = await completeSignIn(
    session,
    flow === 'social' ? 'social' : 'hosted',
    revision,
  );
  if (problem === 'password-confirmation') {
    const mode = openSignupEnabled() ? 'register' : 'invite';
    return finish(withPreviewRevision(`${signupPath(mode)}&problem=${problem}`, revision));
  }
  return finish(
    problem
      ? withPreviewRevision(`/sign-in?problem=${problem}`, revision)
      : (destination ?? '/inbox'),
  );
}
