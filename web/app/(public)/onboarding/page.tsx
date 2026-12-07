import { withAuth } from '@workos-inc/authkit-nextjs';
import { notFound, redirect } from 'next/navigation';
import { openSignupEnabled, pilotEnabled } from '../../../lib/auth-mode';
import { onboardingCountries } from '../../../lib/onboarding';
import { OnboardingWizard } from './wizard';

export default async function Onboarding() {
  if (!pilotEnabled() || !openSignupEnabled()) notFound();
  if ((await withAuth()).user) redirect('/inbox');
  const countries = await onboardingCountries();
  return countries ? (
    <OnboardingWizard countries={countries} />
  ) : (
    <p role="alert">
      Countries couldn’t load. <a href="/onboarding">Try again</a>.
    </p>
  );
}
