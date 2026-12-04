import { signOut, withAuth } from '@workos-inc/authkit-nextjs';
import { notFound, redirect } from 'next/navigation';
import { Suspense } from 'react';
import { apiOrigin } from '../../../lib/api-upstream';
import { pilotCallback, pilotEnabled } from '../../../lib/auth-mode';
import Workspace from '../../../components/workspace';

export const dynamic = 'force-dynamic';

async function signOutAction() {
  'use server';
  if (!pilotEnabled()) notFound();
  await signOut({ returnTo: new URL('/sign-in', pilotCallback()).href });
}

export default async function WorkspacePage() {
  const signedInMode = pilotEnabled();
  const session = signedInMode ? await withAuth() : null;
  const user = session?.user;
  let canAdmin = false;
  if (session?.accessToken) {
    const access = await fetch(`${apiOrigin()}/api/session/access`, {
      headers: { authorization: `Bearer ${session.accessToken}` },
      cache: 'no-store',
      signal: AbortSignal.timeout(5_000),
    }).catch(() => null);
    if (access?.status === 423) redirect('/sign-in?problem=blocked');
    if (access?.ok) canAdmin = (await access.json()).is_admin === true;
  }
  const account = user
    ? {
        name: [user.firstName, user.lastName].filter(Boolean).join(' ') || user.email,
        email: user.email,
        photoUrl: user.profilePictureUrl,
      }
    : undefined;
  return (
    <Suspense fallback={<main>Loading Rolewatch…</main>}>
      <Workspace
        account={account}
        canAdmin={canAdmin}
        signOutAction={signedInMode ? signOutAction : undefined}
      />
    </Suspense>
  );
}
