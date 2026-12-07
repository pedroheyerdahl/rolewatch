import { isIP } from 'node:net';
import { getWorkOS } from '@workos-inc/authkit-nextjs';
import { getIronSession } from 'iron-session';
import { cookies, headers } from 'next/headers';
import { notFound, redirect } from 'next/navigation';
import { apiOrigin } from '../../../lib/api-upstream';
import {
  openSignupEnabled,
  pilotCallback,
  pilotEnabled,
  signupMode,
  signupPath,
  type SignupMode,
} from '../../../lib/auth-mode';
import { completeSignIn } from '../../../lib/complete-sign-in';
import { finishOnboarding, validAttempt } from '../../../lib/onboarding';

export type InviteRequestResult = { submitted: true } | { error: string } | null;
type SignupFields = { firstName: string; lastName: string; email: string };
export type SignupResult = { error: string; fields: SignupFields } | null;
export type VerificationResult = { error: string } | { sent: true } | null;

type PendingVerification = {
  mode: SignupMode;
  email: string;
  token: string;
  userId: string;
};

const requestsByIp = new Map<string, number>();
let requestWindow = 0;

async function publicFormAttempt(form: 'invite' | 'signup') {
  const requestHeaders = await headers();
  const address = requestHeaders.get('x-real-ip') ?? '';
  const ipAddress = isIP(address) ? address : undefined;
  const userAgent = requestHeaders.get('user-agent') ?? undefined;
  if (!ipAddress || !process.env.RAILWAY_ENVIRONMENT_ID) {
    return { ipAddress, userAgent, limited: false };
  }
  const hour = Math.floor(Date.now() / 3_600_000);
  if (hour !== requestWindow) {
    requestsByIp.clear();
    requestWindow = hour;
  }
  const key = `${form}:${ipAddress}`;
  const attempts = requestsByIp.get(key) ?? 0;
  if (attempts < 10) requestsByIp.set(key, attempts + 1);
  return { ipAddress, userAgent, limited: attempts >= 10 };
}

export async function submitInviteRequest(
  source: string | undefined,
  _previous: InviteRequestResult,
  formData: FormData,
): Promise<InviteRequestResult> {
  'use server';
  if (!pilotEnabled() || openSignupEnabled()) notFound();
  const email = formData.get('email');
  if (typeof email !== 'string' || !email.trim() || email.length > 254) {
    return { error: 'Enter a valid email address.' };
  }
  if ((await publicFormAttempt('invite')).limited) {
    return { error: 'Too many requests. Try again later.' };
  }
  const response = await fetch(`${apiOrigin()}/internal/invite-requests`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ email, source }),
    cache: 'no-store',
    signal: AbortSignal.timeout(5_000),
  }).catch(() => null);
  if (response?.ok) return { submitted: true };
  return {
    error:
      response?.status === 422
        ? 'Enter a valid email address.'
        : 'We couldn’t submit your request. Try again.',
  };
}

async function signupSession(attempt: string) {
  const secure = pilotCallback().protocol === 'https:';
  return getIronSession<{ pending?: PendingVerification }>(await cookies(), {
    cookieName: secure ? `__Host-rolewatch-signup-${attempt}` : `rolewatch-signup-${attempt}`,
    password: process.env.WORKOS_COOKIE_PASSWORD ?? '',
    ttl: 600,
    cookieOptions: { httpOnly: true, secure, sameSite: 'lax', path: '/' },
  });
}

export async function signupVerificationEmail(mode: SignupMode, attempt: string) {
  const { pending } = await signupSession(attempt);
  return pending?.mode === mode ? pending.email : undefined;
}

async function finishSignup(
  mode: SignupMode,
  attempt: string,
  session: Parameters<typeof completeSignIn>[0],
): Promise<never> {
  const { problem, openSignupCompleted } = await completeSignIn(session, 'confirmed-password');
  redirect(
    problem
      ? `${signupPath(mode)}&problem=${problem}&attempt=${attempt}`
      : await finishOnboarding(
          attempt,
          session.user.id,
          session.accessToken,
          openSignupCompleted === true,
        ),
  );
}

export async function startEmailSignup(
  mode: SignupMode,
  attempt: string,
  _previous: SignupResult,
  formData: FormData,
): Promise<SignupResult> {
  'use server';
  if (!pilotEnabled() || !signupMode(mode) || !validAttempt(attempt)) notFound();
  const fields = {
    firstName: String(formData.get('firstName') ?? '')
      .trim()
      .slice(0, 100),
    lastName: String(formData.get('lastName') ?? '')
      .trim()
      .slice(0, 100),
    email: String(formData.get('email') ?? '')
      .trim()
      .slice(0, 255),
  };
  const password = formData.get('password');
  if (!fields.firstName || !fields.lastName) return { error: 'Enter your name.', fields };
  if (fields.email.length > 254 || !/^[^\s@]+@[^\s@]+$/.test(fields.email)) {
    return { error: 'Enter a valid email address.', fields };
  }
  if (typeof password !== 'string' || !password) {
    return { error: 'Enter a password.', fields };
  }
  if (Buffer.byteLength(password, 'utf8') > 72) {
    return { error: 'Choose a shorter password. The limit is 72 bytes.', fields };
  }
  if (password !== formData.get('confirmPassword')) {
    return { error: 'Passwords must match.', fields };
  }

  const { ipAddress, userAgent, limited } = await publicFormAttempt('signup');
  if (limited) return { error: 'Too many attempts. Try again later.', fields };
  const workos = getWorkOS().userManagement;
  let account;
  let radarAuthAttemptId: string | undefined;
  try {
    const created = await workos.createUser({ ...fields, password, ipAddress, userAgent });
    account = created;
    radarAuthAttemptId = created.radarAuthAttemptId;
  } catch (error) {
    if (error instanceof Error && 'code' in error && error.code === 'password_strength_error') {
      return { error: 'Choose a stronger password and try again.', fields };
    }
    if (!(
      error instanceof Error &&
      'status' in error &&
      (error.status === 409 || error.status === 422)
    )) {
      return { error: 'We couldn’t create your account. Try again shortly.', fields };
    }
    // A hosted signup or a previously interrupted attempt may have created the account already.
    const existing = await workos.listUsers({ email: fields.email, limit: 1 }).catch(() => null);
    account = existing?.data[0];
    if (!account) {
      return { error: 'We couldn’t create your account. Try again shortly.', fields };
    }
  }

  let auth;
  try {
    auth = await workos.authenticateWithPassword({
      email: account.email,
      password,
      ipAddress,
      userAgent,
      radarAuthAttemptId,
    });
  } catch (error) {
    if (
      !(error instanceof Error) ||
      !('code' in error) ||
      error.code !== 'email_verification_required' ||
      !('pendingAuthenticationToken' in error) ||
      typeof error.pendingAuthenticationToken !== 'string'
    ) {
      return {
        error: 'We couldn’t verify your password. Try again or sign in to reset it.',
        fields,
      };
    }
    const session = await signupSession(attempt);
    session.pending = {
      mode,
      email: account.email,
      token: error.pendingAuthenticationToken,
      userId: account.id,
    };
    await session.save();
    redirect(`${signupPath(mode)}&verify=1&attempt=${attempt}`);
  }
  return finishSignup(mode, attempt, auth);
}

export async function verifyEmailSignup(
  mode: SignupMode,
  attempt: string,
  _previous: VerificationResult,
  formData: FormData,
): Promise<VerificationResult> {
  'use server';
  if (!pilotEnabled() || !signupMode(mode) || !validAttempt(attempt)) notFound();
  const session = await signupSession(attempt);
  const { pending } = session;
  if (!pending || pending.mode !== mode) {
    return { error: 'This verification expired. Start signup again to request a new code.' };
  }
  const workos = getWorkOS().userManagement;
  if (formData.get('operation') === 'resend') {
    try {
      await workos.sendVerificationEmail({ userId: pending.userId });
    } catch (error) {
      if (error instanceof Error && 'status' in error && error.status === 429) {
        return { error: 'Too many codes requested. Try again shortly.' };
      }
      return { error: 'We couldn’t send a new code. Try again shortly.' };
    }
    return { sent: true };
  }

  const code = String(formData.get('code') ?? '').trim();
  if (!/^\d{6}$/.test(code)) return { error: 'Enter the six-digit code.' };
  let auth;
  try {
    auth = await workos.authenticateWithEmailVerification({
      code,
      pendingAuthenticationToken: pending.token,
    });
  } catch {
    return { error: 'That code is incorrect or expired.' };
  }
  session.destroy();
  return finishSignup(mode, attempt, auth);
}
