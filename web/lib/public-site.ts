export const siteOrigin = 'https://rolewatch.app';
export const brazilRemoteJobsGuide = '/guides/remote-jobs-from-brazil';
export const inviteRequestPath = '/sign-in?request=invite';

export function inviteSource(value: string | string[] | undefined) {
  return typeof value === 'string' && value.length <= 32 && value ? value : undefined;
}

export function withInviteSource(path: string, value: string | string[] | undefined) {
  const source = inviteSource(value);
  if (!source) return path;
  const separator = path.includes('?') ? '&' : '?';
  return `${path}${separator}${new URLSearchParams({ utm_source: source })}`;
}
