import { getWorkOS } from '@workos-inc/authkit-nextjs';
import { redirect, notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import {
  authPopupId,
  authVerifierCookie,
  enabledSocialProviders,
  pilotCallback,
  pilotEnabled,
  signupMode,
} from '../../../lib/auth-mode';

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const params = request.nextUrl.searchParams;
  const mode = params.get('mode');
  // Keep the emailed URL stable for existing invites and safe send retries.
  if (mode === 'sign-up') redirect('/sign-in?mode=invite');
  const provider = params.get('provider');
  const social = enabledSocialProviders().find(({ id }) => id === provider);
  if (provider !== null && !social) notFound();

  const callback = pilotCallback();
  const signup = signupMode(mode);
  const workos = getWorkOS();
  const popupParam = params.get('popup');
  const popup = popupParam && authPopupId.test(popupParam) ? popupParam : undefined;
  const state = `rolewatch.${social ? 'social' : 'hosted'}.${signup ?? 'sign-in'}.${crypto.randomUUID()}${popup ? `.${popup}` : ''}`;
  const { codeVerifier, codeChallenge, codeChallengeMethod } = await workos.pkce.generate();
  const url = workos.userManagement.getAuthorizationUrl({
    provider: social?.provider ?? 'authkit',
    screenHint: social ? undefined : signup ? 'sign-up' : 'sign-in',
    redirectUri: callback.href,
    state,
    codeChallenge,
    codeChallengeMethod,
  });
  const response = NextResponse.redirect(url);
  response.cookies.set({
    ...authVerifierCookie(state, callback),
    value: codeVerifier,
    maxAge: 600,
  });
  return response;
}
