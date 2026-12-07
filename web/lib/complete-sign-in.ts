import { saveSession } from '@workos-inc/authkit-nextjs';
import { cookies } from 'next/headers';
import { apiOrigin } from './api-upstream';
import { pilotCallback } from './auth-mode';
import { signupCompletedCookie } from './public-site';

const admissionProblems: Record<number, string> = { 403: 'invite', 409: 'full', 423: 'blocked' };

export async function completeSignIn(
  session: Parameters<typeof saveSession>[0],
  source: 'hosted' | 'social' | 'confirmed-password',
) {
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
    const result = existingOnly ? null : await admission.json().catch(() => null);
    const openSignupCompleted = result?.open_signup_completed === true;
    if (openSignupCompleted && process.env.UMAMI_WEBSITE_ID) {
      (await cookies()).set(signupCompletedCookie, '1', {
        path: '/',
        maxAge: 300,
        sameSite: 'lax',
        secure: callback.protocol === 'https:',
      });
    }
    return { problem: null, openSignupCompleted };
  } catch {
    return { problem: 'session' };
  }
}
