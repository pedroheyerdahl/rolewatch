import { campaignPath, signupEntryParam } from './public-site';

// Match AuthKit's default when no custom session cookie name is configured.
export const workosSessionCookieName = process.env.WORKOS_COOKIE_NAME || 'wos-session';

const socialProviders = [
  { id: 'google', label: 'Google', provider: 'GoogleOAuth' },
  { id: 'microsoft', label: 'Microsoft', provider: 'MicrosoftOAuth' },
  { id: 'linkedin', label: 'LinkedIn', provider: 'LinkedInOAuth' },
  { id: 'apple', label: 'Apple', provider: 'AppleOAuth' },
] as const;

export function pilotEnabled() {
  const mode = process.env.ROLEWATCH_AUTH_MODE ?? '';
  if (mode !== '' && mode !== 'workos')
    throw new Error('ROLEWATCH_AUTH_MODE must be empty or workos');
  return mode === 'workos';
}

export function openSignupEnabled() {
  const value = process.env.ROLEWATCH_INVITE_ONLY ?? '';
  if (value !== '' && value !== 'false' && value !== 'true')
    throw new Error('ROLEWATCH_INVITE_ONLY must be true or false');
  return value !== 'true';
}

export function signupMode(mode: string | null | undefined) {
  if (mode === 'invite' || (mode === 'register' && openSignupEnabled())) return mode;
}

export type SignupMode = NonNullable<ReturnType<typeof signupMode>>;

export function signupPath(mode: SignupMode) {
  return `/sign-in?mode=${mode}`;
}

export function signupEntryPath(campaign: URLSearchParams, entry?: string) {
  const query = new URLSearchParams(campaign);
  if (entry) query.set(signupEntryParam, entry);
  return campaignPath(signupPath('register'), query);
}

export function enabledSocialProviders() {
  const enabled = (process.env.ROLEWATCH_SOCIAL_PROVIDERS ?? 'google')
    .split(',')
    .map((id) => id.trim());
  return socialProviders.filter(({ id }) => enabled.includes(id));
}

export const authState = /^rolewatch\.(hosted|social)\.(?:sign-in|invite|register)\.[a-f0-9-]{36}$/;

/** Cookie settings that prefix the name with `__Host-` whenever the callback is served over HTTPS. */
export function hostCookie(name: string, callback: URL) {
  const secure = callback.protocol === 'https:';
  return {
    name: secure ? `__Host-${name}` : name,
    path: '/',
    sameSite: 'lax' as const,
    httpOnly: true,
    secure,
  };
}

export function pilotCallback() {
  let url: URL;
  try {
    url = new URL(process.env.ROLEWATCH_AUTH_CALLBACK_URL ?? '');
  } catch {
    throw new Error('Set ROLEWATCH_AUTH_CALLBACK_URL to the app’s /auth/callback URL');
  }
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  if (
    (url.protocol !== 'https:' && !(local && url.protocol === 'http:')) ||
    url.pathname !== '/auth/callback' ||
    url.username ||
    url.password ||
    url.search ||
    url.hash
  ) {
    throw new Error('Set ROLEWATCH_AUTH_CALLBACK_URL to the app’s /auth/callback URL');
  }
  return url;
}
