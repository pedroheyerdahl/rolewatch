import { createHmac } from 'node:crypto';
import { isIP } from 'node:net';
import { getIronSession } from 'iron-session';
import { cookies } from 'next/headers';
import { apiOrigin } from './api-upstream';
import { pilotCallback } from './auth-mode';
import type { SearchPreferencesData } from './types';

export type OpeningPreview = {
  title: string;
  company: string;
  location: string;
  salary: string;
  matched_title: string | null;
  matched_skills: string[];
};

export type PreviewCriteria = Pick<
  SearchPreferencesData,
  | 'titles'
  | 'skills'
  | 'residence'
  | 'work_arrangements'
  | 'salary_minimum'
  | 'pay_currency'
  | 'pay_period'
>;

export type PreviewResult =
  { search_id: string; opening: OpeningPreview } | { search_id: null; opening: null };

export function onboardingClientKey(headers: Pick<Headers, 'get'>) {
  const ip = headers.get('x-real-ip') ?? '';
  const secret = process.env.WORKOS_COOKIE_PASSWORD;
  // Railway supplies this address at the public edge. Other requests share the fallback bucket.
  if (!process.env.RAILWAY_ENVIRONMENT_ID || !secret || !isIP(ip)) return '';
  return createHmac('sha256', secret).update(`rolewatch:onboarding:${ip}`).digest('hex');
}

export function validAttempt(value: string | undefined | null): value is string {
  return typeof value === 'string' && /^[a-f0-9-]{36}$/.test(value);
}

export async function searchDraftSession(attempt: string) {
  const secure = pilotCallback().protocol === 'https:';
  return getIronSession<{ searchId?: string; owner?: string; importProfile?: boolean }>(
    await cookies(),
    {
      cookieName: secure ? `__Host-rolewatch-search-${attempt}` : `rolewatch-search-${attempt}`,
      password: process.env.WORKOS_COOKIE_PASSWORD ?? '',
      ttl: 24 * 3600,
      cookieOptions: { httpOnly: true, secure, sameSite: 'lax', path: '/' },
    },
  );
}

async function claimOnboardingSearch(searchId: string, token: string, importProfile: boolean) {
  try {
    const response = await fetch(
      `${apiOrigin()}/api/onboarding/search/${searchId}?import_profile=${importProfile}`,
      {
        method: 'PUT',
        headers: { authorization: `Bearer ${token}` },
        cache: 'no-store',
        signal: AbortSignal.timeout(12000),
      },
    );
    if (response.status === 404) return '/inbox';
    if (!response.ok) return null;
    const result: { opening_id: string | null } = await response.json();
    return result.opening_id ? `/inbox?opening=${encodeURIComponent(result.opening_id)}` : '/inbox';
  } catch {
    return null;
  }
}

export async function finishOnboarding(
  attempt: string | undefined,
  userId: string,
  token: string,
  newAccount?: boolean,
) {
  if (!validAttempt(attempt)) return '/inbox';
  const session = await searchDraftSession(attempt);
  if (!session.searchId || (session.owner ? session.owner !== userId : newAccount === undefined)) {
    return '/inbox';
  }
  const importProfile = session.owner ? session.importProfile === true : newAccount === true;
  const destination = await claimOnboardingSearch(session.searchId, token, importProfile);
  if (destination) {
    session.destroy();
    return destination;
  }
  if (!session.owner) {
    session.owner = userId;
    session.importProfile = importProfile;
    await session.save();
  }
  return `/onboarding/finish?attempt=${attempt}`;
}

export async function onboardingCountries() {
  try {
    const response = await fetch(`${apiOrigin()}/api/countries`, {
      next: { revalidate: 3600 },
      signal: AbortSignal.timeout(5000),
    });
    if (response.ok) {
      const { countries }: { countries: Record<string, string> } = await response.json();
      return Object.entries(countries).sort(([, a], [, b]) => a.localeCompare(b));
    }
  } catch {
    // The onboarding page can retry.
  }
  return null;
}

export function onboardingPreviewEnabled() {
  return (
    process.env.NODE_ENV === 'development' &&
    process.env.ROLEWATCH_ONBOARDING_PREVIEW === '1' &&
    URL.parse(apiOrigin())?.hostname === '127.0.0.1'
  );
}
