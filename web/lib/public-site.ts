export const siteOrigin = 'https://rolewatch.app';
export const brazilRemoteJobsGuide = '/guides/remote-jobs-from-brazil';

export function withInviteSource(path: string, source: string | string[] | undefined) {
  if (typeof source !== 'string' || source.length > 32 || !source) return path;
  const separator = path.includes('?') ? '&' : '?';
  return `${path}${separator}${new URLSearchParams({ utm_source: source })}`;
}
