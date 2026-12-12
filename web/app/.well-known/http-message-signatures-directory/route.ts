import { apiOrigin } from '../../../lib/api-upstream';

export const dynamic = 'force-dynamic';

// The crawler's signed public key directory (Web Bot Auth). The API signs it, so its headers pass through as sent.
export async function GET() {
  const response = await fetch(`${apiOrigin()}/api/web-bot-auth/directory`, { cache: 'no-store' });
  const headers = new Headers();
  for (const name of ['content-type', 'cache-control', 'signature', 'signature-input']) {
    const value = response.headers.get(name);
    if (value) headers.set(name, value);
  }
  return new Response(response.body, { status: response.status, headers });
}
