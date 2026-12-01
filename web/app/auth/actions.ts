'use server';

import { signOut } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import { pilotCallback, pilotEnabled } from '../../auth-mode';

export async function signOutPilot() {
  if (!pilotEnabled()) notFound();
  await signOut({ returnTo: new URL('/sign-in', pilotCallback()).href });
}
