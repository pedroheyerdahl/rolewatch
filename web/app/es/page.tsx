import Landing, { landingMetadata, type LandingSearchParams } from '../(public)/landing';

export const dynamic = 'force-dynamic';
export const metadata = landingMetadata('es');

export default function Page({ searchParams }: { searchParams: LandingSearchParams }) {
  return <Landing locale="es" searchParams={searchParams} />;
}
