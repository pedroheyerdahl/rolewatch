export const siteOrigin = 'https://rolewatch.app';
export const remoteJobGuidePaths = {
  en: '/guides/remote-jobs-from-your-country',
  'pt-BR': '/guides/remote-jobs-from-brazil',
  es: '/guides/empleos-remotos-internacionales',
} as const;
export type GuideLanguage = keyof typeof remoteJobGuidePaths;
export const guideLanguages = Object.keys(remoteJobGuidePaths) as GuideLanguage[];
export const inviteRequestPath = '/sign-in?request=invite';

export function encodeJsonLd(value: unknown) {
  return JSON.stringify(value).replace(/</g, '\\u003c');
}

export function inviteSource(value: string | string[] | undefined) {
  return typeof value === 'string' && value.length <= 32 && value ? value : undefined;
}

export function withInviteSource(path: string, value: string | string[] | undefined) {
  const source = inviteSource(value);
  if (!source) return path;
  const separator = path.includes('?') ? '&' : '?';
  return `${path}${separator}${new URLSearchParams({ utm_source: source })}`;
}
