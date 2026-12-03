import { signOut, withAuth } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import { Suspense } from 'react';
import { pilotCallback, pilotEnabled } from '../../auth-mode';
import Workspace from '../workspace';

export const dynamic = 'force-dynamic';

async function signOutAction() {
  'use server';
  if (!pilotEnabled()) notFound();
  await signOut({ returnTo: new URL('/sign-in', pilotCallback()).href });
}

export default async function Home() {
  const signedInMode = pilotEnabled();
  const user = signedInMode ? (await withAuth()).user : null;
  const account = user ? {
    name: [user.firstName, user.lastName].filter(Boolean).join(' ') || user.email,
    email: user.email,
    photoUrl: user.profilePictureUrl,
  } : undefined;
  return <Suspense fallback={<main>Loading Rolewatch…</main>}>
    <Workspace account={account} signOutAction={signedInMode ? signOutAction : undefined} />
  </Suspense>;
}
