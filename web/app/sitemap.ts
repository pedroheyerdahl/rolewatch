import type { MetadataRoute } from 'next';
import { readGuideTopics } from '../lib/guides';
import { guidesPath, landingPaths, siteOrigin } from '../lib/public-site';

export default function sitemap(): MetadataRoute.Sitemap {
  const editionPaths = readGuideTopics().flatMap(({ editions }) =>
    editions.map(({ path }) => path),
  );
  return [...Object.values(landingPaths), guidesPath, ...editionPaths].map((path) => ({
    url: `${siteOrigin}${path}`,
  }));
}
