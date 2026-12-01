import { notFound } from 'next/navigation';
import { pilotEnabled } from '../../auth-mode';

export const dynamic = 'force-dynamic';

export default async function SignIn({ searchParams }: { searchParams: Promise<{ problem?: string }> }) {
  if (!pilotEnabled()) notFound();
  const { problem } = await searchParams;
  const error = problem === 'invite' ? 'Use the Google account that received your Rolewatch invitation.'
    : problem === 'session' ? 'We couldn’t sign you in. Please try again.' : null;
  return <main className="sign-in">
    <h1>Sign in to Rolewatch</h1>
    <p>Use the Google account on your invitation.</p>
    {error && <p className="error" role="alert">{error}</p>}
    <a className="button-link" href="/auth/start">Continue to sign in</a>
  </main>;
}
