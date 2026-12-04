export function apiOrigin() {
  return (process.env.API_ORIGIN || 'http://127.0.0.1:8000').replace(/\/$/, '');
}
