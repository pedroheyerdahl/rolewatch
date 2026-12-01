export function pilotEnabled() {
  const mode = process.env.ROLEWATCH_AUTH_MODE ?? '';
  if (mode !== '' && mode !== 'workos') throw new Error('ROLEWATCH_AUTH_MODE must be empty or workos');
  return mode === 'workos';
}

export function pilotCallback() {
  const url = new URL(process.env.ROLEWATCH_AUTH_CALLBACK_URL ?? '');
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  if ((url.protocol !== 'https:' && !(local && url.protocol === 'http:')) || url.pathname !== '/auth/callback'
      || url.username || url.password || url.search || url.hash) {
    throw new Error('Set ROLEWATCH_AUTH_CALLBACK_URL to the app’s /auth/callback URL');
  }
  return url;
}
