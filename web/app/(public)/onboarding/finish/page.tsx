import { retryOnboardingClaim } from '../actions';

export default async function FinishOnboarding({
  searchParams,
}: {
  searchParams: Promise<{ attempt?: string }>;
}) {
  const { attempt } = await searchParams;
  return (
    <>
      <h1>Finish adding your matches</h1>
      <p>We couldn’t move your matches into your inbox. Try again to keep the same results.</p>
      <form className="entry-form" action={retryOnboardingClaim.bind(null, attempt)}>
        <button type="submit">Try again</button>
      </form>
    </>
  );
}
