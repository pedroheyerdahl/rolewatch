import { getWorkOS } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import { completeSignIn } from '../../../lib/complete-sign-in';
import { finishOnboarding } from '../../../lib/onboarding';
import {
  authState,
  authVerifierCookie,
  openSignupEnabled,
  pilotCallback,
  pilotEnabled,
  signupPath,
} from '../../../lib/auth-mode';

const noStore = { 'Cache-Control': 'no-store' };

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const callback = pilotCallback();
  const params = request.nextUrl.searchParams;
  const [state, flow] = authState.exec(params.get('state') ?? '') ?? [];
  const cookie = state ? authVerifierCookie(state, callback) : null;
  const verifier = cookie && request.cookies.get(cookie.name)?.value;
  let codeVerifier: string | undefined;
  let attempt: string | undefined;
  try {
    ({ codeVerifier, attempt } = JSON.parse(verifier ?? ''));
  } catch {
    codeVerifier = verifier || undefined;
  }

  function finish(path: string) {
    const response = NextResponse.redirect(new URL(path, callback), { headers: noStore });
    if (cookie) response.cookies.set({ ...cookie, value: '', expires: new Date(0) });
    return response;
  }

  const attemptSuffix = attempt ? `&attempt=${encodeURIComponent(attempt)}` : '';
  const failed = `/sign-in?problem=session${attemptSuffix}`;
  const code = params.get('code');
  if (!codeVerifier || !code) return finish(failed);

  // Hosted AuthKit can handle challenges that prevent a direct social exchange.
  const session = await getWorkOS()
    .userManagement.authenticateWithCode({ code, codeVerifier })
    .catch(() => null);
  if (!session?.accessToken || !session.refreshToken) {
    return finish(
      flow === 'social'
        ? `/auth/start${attempt ? `?attempt=${encodeURIComponent(attempt)}` : ''}`
        : failed,
    );
  }

  const { problem, openSignupCompleted } = await completeSignIn(
    session,
    flow === 'social' ? 'social' : 'hosted',
  );
  if (problem === 'password-confirmation') {
    const mode = openSignupEnabled() ? 'register' : 'invite';
    return finish(
      `${signupPath(mode)}&problem=${problem}${attempt ? `&attempt=${encodeURIComponent(attempt)}` : ''}`,
    );
  }
  return finish(
    problem
      ? `/sign-in?problem=${problem}${attemptSuffix}`
      : await finishOnboarding(
          attempt,
          session.user.id,
          session.accessToken,
          openSignupCompleted === true,
        ),
  );
}
