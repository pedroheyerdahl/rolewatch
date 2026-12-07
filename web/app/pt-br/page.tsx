import Landing, { landingMetadata, type LandingSearchParams } from '../(public)/landing';

export const dynamic = 'force-dynamic';
export const metadata = landingMetadata('pt-BR');

export default function Page({ searchParams }: { searchParams: LandingSearchParams }) {
  return <Landing locale="pt-BR" searchParams={searchParams} />;
}
