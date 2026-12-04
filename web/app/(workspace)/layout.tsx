import { signOut } from '@workos-inc/authkit-nextjs';
import { notFound } from 'next/navigation';
import type { ReactNode } from 'react';
import { pilotCallback, pilotEnabled } from '../../lib/auth-mode';
import Workspace from '../../components/workspace';
import { workspaceSession } from './session';

export const dynamic = 'force-dynamic';

async function signOutAction() {
  'use server';
  if (!pilotEnabled()) notFound();
  await signOut({ returnTo: new URL('/sign-in', pilotCallback()).href });
}

export default async function WorkspaceLayout({ children }: { children: ReactNode }) {
  const signedInMode = pilotEnabled();
  const { user, canAdmin } = await workspaceSession();
  const account = user
    ? {
        name: [user.firstName, user.lastName].filter(Boolean).join(' ') || user.email,
        email: user.email,
        photoUrl: user.profilePictureUrl,
      }
    : undefined;
  return (
    <Workspace
      account={account}
      canAdmin={canAdmin}
      signOutAction={signedInMode ? signOutAction : undefined}
    >
      {children}
    </Workspace>
  );
}
