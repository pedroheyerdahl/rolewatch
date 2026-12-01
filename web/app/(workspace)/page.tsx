import { signOut } from '@workos-inc/authkit-nextjs';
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

export default function Home() {
  return <Suspense fallback={<main className="shell-loading">Loading Rolewatch…</main>}>
    <Workspace signOutAction={pilotEnabled() ? signOutAction : undefined} />
  </Suspense>;
}
