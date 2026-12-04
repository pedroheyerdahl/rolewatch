import { saveSession } from '@workos-inc/authkit-nextjs';
import { apiOrigin } from './api-upstream';
import { pilotCallback } from './auth-mode';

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
    await saveSession(
      { accessToken, refreshToken, user, impersonator, authenticationMethod },
      pilotCallback().href,
    );
    return { problem: null };
  } catch {
    return { problem: 'session' };
  }
}
