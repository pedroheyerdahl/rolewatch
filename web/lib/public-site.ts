export const siteOrigin = 'https://rolewatch.app';
export const guidesPath = '/guides';
export const brazilRemoteJobsGuidePath = '/guides/remote-jobs-from-brazil';
export const inviteRequestPath = '/sign-in?request=invite';
export const signupCompletedCookie = 'rolewatch-signup-completed';

export function encodeJsonLd(value: unknown) {
  return JSON.stringify(value).replace(/</g, '\\u003c');
}

export function inviteSource(value: string | string[] | undefined) {
  return typeof value === 'string' && value.length <= 32 && value ? value : undefined;
}

export function withInviteSource(path: string, value: string | string[] | undefined) {
  const source = inviteSource(value);
  if (!source) return path;
  const url = URL.parse(path, siteOrigin);
  if (url?.origin !== siteOrigin) return path;
  url.searchParams.set('utm_source', source);
  return url.pathname.startsWith('//') ? url.href : `${url.pathname}${url.search}${url.hash}`;
}
