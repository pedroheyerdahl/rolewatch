import { signOut } from '@workos-inc/authkit-nextjs';
import { cookies } from 'next/headers';
import { notFound } from 'next/navigation';
import type { ReactNode } from 'react';
import { openSignupEnabled, pilotCallback, pilotEnabled } from '../../lib/auth-mode';
import { betaNoticeCookie } from '../../lib/browser-preferences';
import { QueryProvider } from '../../components/query-provider';
import Workspace from '../../components/workspace';
import { SiteDocument, siteMetadata } from '../site-document';
import { workspaceSession } from './session';
import '../../components/workspace.css';
import '../../components/jobs.css';
import '../../components/settings.css';
import '../../components/pilot-admin.css';
import '../../components/stats.css';

export const dynamic = 'force-dynamic';
export const metadata = siteMetadata;

async function signOutAction() {
  'use server';
  if (!pilotEnabled()) notFound();
  await signOut({ returnTo: new URL('/sign-in', pilotCallback()).href });
}

export default async function WorkspaceLayout({ children }: { children: ReactNode }) {
  const signedInMode = pilotEnabled();
  const { user, canAdmin } = await workspaceSession();
  const dismissed = (await cookies()).get(betaNoticeCookie)?.value === '1';
  const account = user
    ? {
        name: [user.firstName, user.lastName].filter(Boolean).join(' ') || user.email,
        email: user.email,
        photoUrl: user.profilePictureUrl,
      }
    : undefined;
  return (
    <SiteDocument>
      <QueryProvider>
        <Workspace
          account={account}
          canAdmin={canAdmin}
          inviteOnly={signedInMode && !openSignupEnabled()}
          betaNoticeDismissed={dismissed}
          signOutAction={signedInMode ? signOutAction : undefined}
        >
          {children}
        </Workspace>
      </QueryProvider>
    </SiteDocument>
  );
}
