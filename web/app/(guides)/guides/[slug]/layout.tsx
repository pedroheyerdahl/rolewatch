import { findGuideEdition } from '../../../../lib/guides';
import { readLocale } from '../../../../lib/locale';
import { guidesPath } from '../../../../lib/public-site';
import { SiteDocument, siteMetadata } from '../../../site-document';

export const metadata = siteMetadata;

// A guide has its own root layout so leaving it reloads the document in the visitor's language.
export default async function Layout({
  children,
  params,
}: Readonly<{ children: React.ReactNode; params: Promise<{ slug: string }> }>) {
  const guide = findGuideEdition(`${guidesPath}/${(await params).slug}`)?.guide;
  return <SiteDocument lang={readLocale(guide?.language)}>{children}</SiteDocument>;
}
