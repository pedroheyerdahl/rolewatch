import { cookies } from 'next/headers';
import { JobWorkspace } from '../../../components/job-workspace';
import { SignupConversion } from '../../../components/landing-analytics';
import { signupCompletedCookie } from '../../../lib/public-site';

export default async function InboxPage() {
  const websiteId = process.env.UMAMI_WEBSITE_ID;
  return (
    <>
      {websiteId && (await cookies()).get(signupCompletedCookie)?.value === '1' && (
        <SignupConversion websiteId={websiteId} />
      )}
      <JobWorkspace queue="review" />
    </>
  );
}
