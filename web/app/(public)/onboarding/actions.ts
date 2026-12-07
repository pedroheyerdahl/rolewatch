'use server';

import { withAuth } from '@workos-inc/authkit-nextjs';
import { headers } from 'next/headers';
import { notFound, redirect } from 'next/navigation';
import { apiOrigin } from '../../../lib/api-upstream';
import { openSignupEnabled, pilotEnabled, signupPath } from '../../../lib/auth-mode';
import {
  finishOnboarding,
  onboardingClientKey,
  searchDraftSession,
  validAttempt,
  type PreviewCriteria,
  type PreviewResult,
} from '../../../lib/onboarding';
import type { ParsedResume } from '../../../lib/types';

export async function findOnboardingMatches(
  criteria: PreviewCriteria,
  profileDraft: ParsedResume | null,
): Promise<PreviewResult | { error: string }> {
  if (!pilotEnabled() || !openSignupEnabled()) notFound();
  try {
    const response = await fetch(`${apiOrigin()}/api/onboarding/search`, {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        'x-rolewatch-preview-client': onboardingClientKey(await headers()),
      },
      cache: 'no-store',
      signal: AbortSignal.timeout(20000),
      body: JSON.stringify({ ...criteria, profile_draft: profileDraft ?? undefined }),
    });
    if (!response.ok) {
      const problem: { detail?: unknown } | null = await response.json().catch(() => null);
      return {
        error:
          typeof problem?.detail === 'string'
            ? problem.detail
            : 'Couldn’t check employer postings. Try again.',
      };
    }
    return await response.json();
  } catch {
    return { error: 'Couldn’t check employer postings. Try again.' };
  }
}

export async function openMatchedRole(data: FormData) {
  if (!pilotEnabled() || !openSignupEnabled()) notFound();
  const searchId = data.get('searchId');
  if (typeof searchId !== 'string' || !validAttempt(searchId)) redirect('/onboarding');
  const attempt = crypto.randomUUID();
  const session = await searchDraftSession(attempt);
  session.searchId = searchId;
  await session.save();
  redirect(`${signupPath('register')}&attempt=${attempt}`);
}

export async function retryOnboardingClaim(attempt: string | undefined) {
  const { accessToken, user } = await withAuth();
  if (!user || !accessToken) redirect('/sign-in');
  redirect(await finishOnboarding(attempt, user.id, accessToken));
}
