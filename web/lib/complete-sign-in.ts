import { saveSession } from '@workos-inc/authkit-nextjs';
import { cookies } from 'next/headers';
import { apiOrigin } from './api-upstream';
import { pilotCallback } from './auth-mode';
import { claimGuestPreview } from './guest-preview';
import {
  googleAdsClickCookie,
  googleAdsSignupCookie,
  googleAdsSignupPath,
  googleAdsSignupSettings,
} from './google-ads';
import { signupCompletedCookie } from './public-site';

export type SignInProblem = 'invite' | 'full' | 'blocked' | 'session' | 'password-confirmation';
const admissionProblems: Record<number, SignInProblem> = {
  403: 'invite',
  409: 'full',
  423: 'blocked',
};

export async function completeSignIn(
  session: Parameters<typeof saveSession>[0],
  source: 'hosted' | 'social' | 'confirmed-password',
  previewRevision?: string,
): Promise<{
  problem: SignInProblem | null;
  destination?: typeof googleAdsSignupPath | '/preview?review=1';
}> {
  const { accessToken, refreshToken, user, impersonator, authenticationMethod } = session;
  if (!accessToken || !refreshToken) return { problem: 'session' };
  const existingOnly =
    source !== 'confirmed-password' &&
    (authenticationMethod === 'Password' || (source === 'hosted' && !authenticationMethod));
  try {
    const admission = await fetch(`${apiOrigin()}/api/session${existingOnly ? '/existing' : ''}`, {
      headers: { authorization: `Bearer ${accessToken}` },
      cache: 'no-store',
      signal: AbortSignal.timeout(10000),
    });
    if (existingOnly && admission.status === 412) return { problem: 'password-confirmation' };
    if (!admission.ok) return { problem: admissionProblems[admission.status] ?? 'session' };
    const callback = pilotCallback();
    await saveSession(
      { accessToken, refreshToken, user, impersonator, authenticationMethod },
      callback.href,
    );
    const previewNeedsReview = Boolean(
      !existingOnly && previewRevision && !(await claimGuestPreview(accessToken, previewRevision)),
    );
    const umami = process.env.UMAMI_WEBSITE_ID;
    const googleAds = googleAdsSignupSettings();
    if (!existingOnly && (umami || googleAds)) {
      const result = await admission.json().catch(() => null);
      if (result?.open_signup_completed === true) {
        const cookieStore = await cookies();
        const options = {
          maxAge: 300,
          sameSite: 'lax' as const,
          secure: callback.protocol === 'https:',
        };
        if (umami) cookieStore.set(signupCompletedCookie, '1', { ...options, path: '/' });
        if (googleAds && cookieStore.get(googleAdsClickCookie)?.value === '1') {
          cookieStore.set(googleAdsSignupCookie, previewNeedsReview ? 'review' : '1', {
            ...options,
            httpOnly: true,
            path: googleAdsSignupPath,
          });
          return { problem: null, destination: googleAdsSignupPath };
        }
      }
    }
    return { problem: null, destination: previewNeedsReview ? '/preview?review=1' : undefined };
  } catch {
    return { problem: 'session' };
  }
}
