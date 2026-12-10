import { saveSession } from '@workos-inc/authkit-nextjs';
import { cookies } from 'next/headers';
import { apiOrigin } from './api-upstream';
import { pilotCallback } from './auth-mode';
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
): Promise<{ problem: SignInProblem | null }> {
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
    if (!existingOnly && process.env.UMAMI_WEBSITE_ID) {
      const result = await admission.json().catch(() => null);
      if (result?.open_signup_completed === true) {
        (await cookies()).set(signupCompletedCookie, '1', {
          path: '/',
          maxAge: 300,
          sameSite: 'lax',
          secure: callback.protocol === 'https:',
        });
      }
    }
    return { problem: null };
  } catch {
    return { problem: 'session' };
  }
}
