import type { MetadataRoute } from 'next';
import { brazilRemoteJobsGuide, siteOrigin } from '../lib/public-site';

export default function sitemap(): MetadataRoute.Sitemap {
  return ['/', brazilRemoteJobsGuide].map((path) => ({ url: `${siteOrigin}${path}` }));
}
