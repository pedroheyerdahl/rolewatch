import { getWorkOS } from '@workos-inc/authkit-nextjs';
import { redirect, notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import {
  hostCookie,
  enabledSocialProviders,
  pilotCallback,
  pilotEnabled,
  signupMode,
  signupPath,
} from '../../../lib/auth-mode';
import {
  previewRevision,
  previewRevisionParam,
  withPreviewRevision,
} from '../../../lib/public-site';

export async function GET(request: NextRequest) {
  if (!pilotEnabled()) notFound();
  const params = request.nextUrl.searchParams;
  const mode = params.get('mode');
  // Keep the emailed URL stable for existing invites and safe send retries.
  if (mode === 'sign-up') redirect(signupPath('invite'));
  const provider = params.get('provider');
  const social = enabledSocialProviders().find(({ id }) => id === provider);
  if (provider !== null && !social) notFound();
  const signup = signupMode(mode);
  const revision = previewRevision(params.get(previewRevisionParam));
  if (signup && !social) redirect(withPreviewRevision(signupPath(signup), revision));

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
    ...hostCookie(state, callback),
    value: codeVerifier,
    maxAge: 600,
  });
  if (revision)
    response.cookies.set({
      ...hostCookie(`${state}.preview`, callback),
      value: revision,
      maxAge: 600,
    });
  return response;
}
