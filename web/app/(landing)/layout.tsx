import { SiteDocument, siteMetadata } from '../site-document';

export const metadata = siteMetadata;

export default function Layout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <SiteDocument lang="en">{children}</SiteDocument>;
}
