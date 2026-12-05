import type { MetadataRoute } from 'next';
import { remoteJobGuidePaths, siteOrigin } from '../lib/public-site';

export default function sitemap(): MetadataRoute.Sitemap {
  return ['/', ...Object.values(remoteJobGuidePaths)].map((path) => ({
    url: `${siteOrigin}${path}`,
  }));
}
