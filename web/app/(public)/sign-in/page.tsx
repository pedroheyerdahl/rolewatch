import { notFound } from 'next/navigation';
import type { Metadata } from 'next';
import { pilotEnabled } from '../../../auth-mode';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Sign in | Rolewatch' };

export default async function SignIn({ searchParams }: { searchParams: Promise<{ problem?: string }> }) {
  if (!pilotEnabled()) notFound();
  const { problem } = await searchParams;
  const error = problem === 'invite' ? 'Use the Google account that received your Rolewatch invitation.'
    : problem === 'session' ? 'We couldn’t sign you in. Please try again.' : null;
  return <main id="public-content" className="sign-in" tabIndex={-1}>
    <div className="sign-in-panel">
      <h1>Sign in to Rolewatch</h1>
      {problem !== 'invite' && <p>Use the Google account on your invitation.</p>}
      {error && <p className="error" role="alert">{error}</p>}
      <a className="button-link" href="/auth/start">Continue with Google</a>
    </div>
    <a className="sign-in-back" href="/welcome">About Rolewatch</a>
  </main>;
}
