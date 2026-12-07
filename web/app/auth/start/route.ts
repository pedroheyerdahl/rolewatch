import { getWorkOS } from '@workos-inc/authkit-nextjs';
import { redirect, notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import { validAttempt } from '../../../lib/onboarding';
import {
  authVerifierCookie,
  enabledSocialProviders,
  pilotCallback,
  pilotEnabled,
  signupMode,
  signupPath,
} from '../../../lib/auth-mode';

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const params = request.nextUrl.searchParams;
  const mode = params.get('mode');
  const attempt = params.get('attempt');
  const attemptQuery = validAttempt(attempt) ? `&attempt=${attempt}` : '';
  // Keep the emailed URL stable for existing invites and safe send retries.
  if (mode === 'sign-up') redirect(signupPath('invite'));
  const provider = params.get('provider');
  const social = enabledSocialProviders().find(({ id }) => id === provider);
  if (provider !== null && !social) notFound();
  const signup = signupMode(mode);
  if (signup && !social) redirect(`${signupPath(signup)}${attemptQuery}`);

  const callback = pilotCallback();
  const workos = getWorkOS();
  const state = `rolewatch.${social ? 'social' : 'hosted'}.${signup ?? 'sign-in'}.${crypto.randomUUID()}`;
  const { codeVerifier, codeChallenge, codeChallengeMethod } = await workos.pkce.generate();
  const url = workos.userManagement.getAuthorizationUrl({
    provider: social?.provider ?? 'authkit',
    screenHint: social ? undefined : 'sign-in',
    redirectUri: callback.href,
    state,
    codeChallenge,
    codeChallengeMethod,
  });
  const response = NextResponse.redirect(url);
  response.cookies.set({
    ...authVerifierCookie(state, callback),
    value: JSON.stringify({ codeVerifier, attempt: validAttempt(attempt) ? attempt : undefined }),
    maxAge: 600,
  });
  return response;
}
