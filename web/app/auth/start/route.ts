import { getWorkOS } from '@workos-inc/authkit-nextjs';
import { redirect, notFound } from 'next/navigation';
import { type NextRequest, NextResponse } from 'next/server';
import {
  hostCookie,
  enabledSocialProviders,
  pilotCallback,
  pilotEnabled,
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
  const provider = params.get('provider');
  const social = enabledSocialProviders().find(({ id }) => id === provider);
  if (provider !== null && !social) notFound();
  const signup = params.get('mode') === 'register';
  const revision = previewRevision(params.get(previewRevisionParam));
  if (signup && !social) redirect(withPreviewRevision(signupPath, revision));

  const callback = pilotCallback();
  const workos = getWorkOS();
  const state = `rolewatch.${social ? 'social' : 'hosted'}.${signup ? 'register' : 'sign-in'}.${crypto.randomUUID()}`;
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
