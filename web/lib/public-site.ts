export const siteOrigin = 'https://rolewatch.app';
export const landingPaths = { en: '/', 'pt-BR': '/pt-br', es: '/es' } as const;
export const guidesPath = '/guides';
export const signupEntryParam = 'signup_entry';
export const previewRevisionParam = 'preview_revision';
export const campaignKeys = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term'];
export const inviteRequestPath = '/sign-in?request=invite';
export const signupCompletedCookie = 'rolewatch-signup-completed';
export const analyticsOptOutKey = 'umami.disabled';

export function parseGuideSignupEntry(entry: unknown) {
  if (typeof entry !== 'string') return;
  const match = /^([a-z0-9]+(?:-[a-z0-9]+)*):[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/.exec(entry);
  if (match) return { entry, path: `${guidesPath}/${match[1]}` };
}

export function campaignQuery(
  query: URLSearchParams | Record<string, string | string[] | undefined>,
) {
  const campaign = new URLSearchParams();
  for (const key of campaignKeys) {
    const value = query instanceof URLSearchParams ? query.get(key) : query[key];
    const first = Array.isArray(value) ? value[0] : value;
    if (first) campaign.set(key, first);
  }
  return campaign;
}

export function campaignPath(path: string, campaign: URLSearchParams) {
  if (!campaign.size) return path;
  const url = URL.parse(path, siteOrigin);
  if (url?.origin !== siteOrigin || url.protocol !== 'https:') return path;
  for (const [key, value] of campaign) url.searchParams.set(key, value);
  return url.pathname.startsWith('//') ? url.href : `${url.pathname}${url.search}${url.hash}`;
}

export function previewRevision(value: unknown) {
  return typeof value === 'string' &&
    /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?\+00:00$/.test(value)
    ? value
    : undefined;
}

export function withPreviewRevision(path: string, revision?: string) {
  return revision
    ? campaignPath(path, new URLSearchParams({ [previewRevisionParam]: revision }))
    : path;
}

export function encodeJsonLd(value: unknown) {
  return JSON.stringify(value).replace(/</g, '\\u003c');
}

export function inviteSource(value: string | string[] | undefined) {
  return typeof value === 'string' && value.length <= 32 && value ? value : undefined;
}
