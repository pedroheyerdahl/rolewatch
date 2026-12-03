export function pilotEnabled() {
  const mode = process.env.ROLEWATCH_AUTH_MODE ?? '';
  if (mode !== '' && mode !== 'workos')
    throw new Error('ROLEWATCH_AUTH_MODE must be empty or workos');
  return mode === 'workos';
}

export function openSignupEnabled() {
  return Boolean(process.env.ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES);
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
