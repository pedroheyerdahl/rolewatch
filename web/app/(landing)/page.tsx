import Landing, { landingMetadata, type LandingSearchParams } from '../(public)/landing';

export const dynamic = 'force-dynamic';
export const metadata = landingMetadata('en');

export default function Page({ searchParams }: { searchParams: LandingSearchParams }) {
  return <Landing locale="en" searchParams={searchParams} />;
}
