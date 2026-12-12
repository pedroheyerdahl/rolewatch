import { getIronSession } from 'iron-session';
import { cookies } from 'next/headers';
import { apiOrigin } from './api-upstream';
import { hostCookie, openSignupEnabled, pilotCallback, pilotEnabled } from './auth-mode';
import { publicFormAttempt } from './public-form';

type GuestPreview = { previewId?: string; verifiedUntil?: number };
export type GuestMatch = {
  title: string;
  company: string;
  location: string | null;
  work_location: { arrangement: 'remote' | 'hybrid' | 'onsite'; places: string[] } | null;
  salary: string | null;
  needs_review: boolean;
};

const verifiedFor = 30 * 60_000;
export const legacyGuestFocusLimit = 1;

/** A signed-out visitor can preview matches where anyone can sign up. Railway also needs Turnstile keys. */
export function guestPreviewEnabled() {
  const turnstile = Boolean(process.env.TURNSTILE_SITE_KEY && process.env.TURNSTILE_SECRET_KEY);
  return (
    pilotEnabled() && openSignupEnabled() && (turnstile || !process.env.RAILWAY_ENVIRONMENT_ID)
  );
}

async function guestPreviewSession() {
  const { name: cookieName, ...cookieOptions } = hostCookie('rolewatch-preview', pilotCallback());
  return getIronSession<GuestPreview>(await cookies(), {
    cookieName,
    password: process.env.WORKOS_COOKIE_PASSWORD ?? '',
    ttl: 24 * 60 * 60,
    cookieOptions,
  });
}

/** Give the browser its retry cookie before it starts a request that can time out. */
export async function prepareGuestPreview() {
  if (!guestPreviewEnabled()) return new Response(null, { status: 404 });
  const session = await guestPreviewSession();
  if (!session.previewId) {
    session.previewId = crypto.randomUUID();
    await session.save();
  }
  return new Response(null, { status: 204 });
}

async function turnstilePassed(token: string | null, ipAddress?: string) {
  const secret = process.env.TURNSTILE_SECRET_KEY;
  if (!secret) return true;
  if (!token) return false;
  const body = new URLSearchParams({ secret, response: token });
  if (ipAddress) body.set('remoteip', ipAddress);
  const result = await fetch('https://challenges.cloudflare.com/turnstile/v0/siteverify', {
    method: 'POST',
    body,
    cache: 'no-store',
    signal: AbortSignal.timeout(5_000),
  })
    .then((response) => response.json())
    .catch(() => null);
  return result?.success === true;
}

/**
 * Send one preview step to the API for a visitor who passed Turnstile in the last half hour, and keep the preview id
 * the API returns so signup can claim it. Errors come back as a bare status for the page to explain, and a spent daily
 * budget as `full`.
 */
export async function guestPreviewStep(
  request: Request,
  path: 'guest-preview' | 'guest-preview/resume',
  init: (previewId?: string) => RequestInit,
) {
  if (!guestPreviewEnabled()) return Response.json({}, { status: 404 });
  const { ipAddress, limited } = await publicFormAttempt('preview');
  if (limited) return Response.json({}, { status: 429 });
  const session = await guestPreviewSession();
  if (!session.verifiedUntil || session.verifiedUntil < Date.now()) {
    if (!(await turnstilePassed(request.headers.get('x-turnstile-token'), ipAddress))) {
      return Response.json({}, { status: 403 });
    }
    session.verifiedUntil = Date.now() + verifiedFor;
  }
  // Tabs loaded before the preparation step still send POST directly.
  if (path === 'guest-preview') session.previewId ??= crypto.randomUUID();
  const timeout = AbortSignal.timeout(120_000);
  const response = await fetch(`${apiOrigin()}/internal/${path}`, {
    method: 'POST',
    cache: 'no-store',
    signal: path === 'guest-preview/resume' ? AbortSignal.any([timeout, request.signal]) : timeout,
    ...init(session.previewId),
  }).catch(() => null);
  const result = await response?.json().catch(() => null);
  // A spent daily budget still keeps the answers, so signup can carry them over.
  if (path === 'guest-preview' && response?.status === 410) session.previewId = crypto.randomUUID();
  else if (result?.preview_id) session.previewId = result.preview_id;
  await session.save();
  if (response?.status === 429) return Response.json({ full: true }, { status: 503 });
  if (path === 'guest-preview' && response?.status === 422 && Array.isArray(result?.detail)) {
    for (const entry of result.detail) {
      const limit: unknown = entry?.ctx?.max_length;
      if (
        entry?.type === 'too_long' &&
        JSON.stringify(entry.loc) === '["body","answers","skills"]' &&
        typeof limit === 'number' &&
        Number.isSafeInteger(limit) &&
        limit > 0
      ) {
        return Response.json({ focus_limit: limit }, { status: 422 });
      }
    }
  }
  if (!response?.ok)
    return Response.json({}, { status: response?.status ?? (timeout.aborted ? 504 : 502) });
  if (!result) return Response.json({}, { status: timeout.aborted ? 504 : 502 });
  // The id stays in the signed cookie, out of the page.
  delete result.preview_id;
  return Response.json(result);
}

/** Carry a visitor's preview answers into the account that just signed in, which keeps its own if it has any. */
export async function claimGuestPreview(accessToken: string) {
  const session = await guestPreviewSession();
  if (!session.previewId) return;
  await fetch(`${apiOrigin()}/api/guest-preview/claim`, {
    method: 'POST',
    headers: { authorization: `Bearer ${accessToken}`, 'content-type': 'application/json' },
    body: JSON.stringify({ preview_id: session.previewId }),
    cache: 'no-store',
    signal: AbortSignal.timeout(5_000),
  }).catch(() => null);
  session.destroy();
}
