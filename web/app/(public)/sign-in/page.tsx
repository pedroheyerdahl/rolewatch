import { notFound } from 'next/navigation';
import type { Metadata } from 'next';
import { openSignupEnabled, pilotEnabled } from '../../../auth-mode';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Sign in | Rolewatch' };

export default async function SignIn({ searchParams }: { searchParams: Promise<{ problem?: string }> }) {
  if (!pilotEnabled()) notFound();
  const { problem } = await searchParams;
  const open = openSignupEnabled();
  const error = problem === 'invite' ? (open ? 'Use a Google account with a verified email address.'
    : 'Use the Google account that received your Rolewatch invitation.')
    : problem === 'full' ? 'The pilot is full. If you already joined, use the Google account you signed up with.'
    : problem === 'blocked' ? 'This workspace is blocked. Contact the pilot owner if you need help.'
    : problem === 'session' ? 'We couldn’t sign you in. Please try again.' : null;
  return <div className="public-shell">
    <a className="skip-link" href="#public-content">Skip to content</a>
    <header className="public-header">
      <a className="brand" href="/"><span className="brand-mark" aria-hidden="true">◎</span>Rolewatch</a>
    </header>
    <main id="public-content" className="sign-in" tabIndex={-1}>
      <div className="sign-in-panel">
        <h1>Sign in to Rolewatch</h1>
        {problem !== 'invite' && problem !== 'full' && problem !== 'blocked' && <p>
          {open ? 'Use your Google account to get started.' : 'Use the Google account on your invitation.'}
        </p>}
        {error && <p className="error" role="alert">{error}</p>}
        <a className="button-link" href="/auth/start">Continue with Google</a>
      </div>
      <a className="sign-in-back" href="/">About Rolewatch</a>
    </main>
  </div>;
}
