import { getWorkOS } from '@workos-inc/authkit-nextjs';
import { getIronSession } from 'iron-session';
import { cookies } from 'next/headers';
import { notFound, redirect } from 'next/navigation';
import { hostCookie, pilotCallback, pilotEnabled, signupPath } from '../../../lib/auth-mode';
import { completeSignIn } from '../../../lib/complete-sign-in';
import { publicFormAttempt } from '../../../lib/public-form';
import { withPreviewRevision } from '../../../lib/public-site';
import type { PublicMessage } from '../public-messages';

type SignupFields = { firstName: string; lastName: string; email: string };
export type SignupResult = { error: PublicMessage; fields: SignupFields } | null;
export type VerificationResult = { error: PublicMessage } | { sent: true } | null;

type PendingVerification = {
  email: string;
  token: string;
  userId: string;
  previewRevision?: string;
};

async function signupSession() {
  const { name: cookieName, ...cookieOptions } = hostCookie('rolewatch-signup', pilotCallback());
  return getIronSession<{ pending?: PendingVerification }>(await cookies(), {
    cookieName,
    password: process.env.WORKOS_COOKIE_PASSWORD ?? '',
    ttl: 600,
    cookieOptions,
  });
}

export async function signupVerificationEmail() {
  const { pending } = await signupSession();
  return pending?.email;
}

async function finishSignup(
  session: Parameters<typeof completeSignIn>[0],
  previewRevision?: string,
): Promise<never> {
  const { problem, destination } = await completeSignIn(
    session,
    'confirmed-password',
    previewRevision,
  );
  redirect(
    problem
      ? withPreviewRevision(`${signupPath}&problem=${problem}`, previewRevision)
      : (destination ?? '/inbox'),
  );
}

export async function startEmailSignup(
  previewRevision: string | undefined,
  _previous: SignupResult,
  formData: FormData,
): Promise<SignupResult> {
  'use server';
  if (!pilotEnabled()) notFound();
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
    const session = await signupSession();
    session.pending = {
      email: account.email,
      token: error.pendingAuthenticationToken,
      userId: account.id,
      previewRevision,
    };
    await session.save();
    redirect(withPreviewRevision(`${signupPath}&verify=1`, previewRevision));
  }
  return finishSignup(auth, previewRevision);
}

export async function verifyEmailSignup(
  _previous: VerificationResult,
  formData: FormData,
): Promise<VerificationResult> {
  'use server';
  if (!pilotEnabled()) notFound();
  const session = await signupSession();
  const { pending } = session;
  if (!pending) {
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
  return finishSignup(auth, pending.previewRevision);
}
