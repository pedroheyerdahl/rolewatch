import type { NextRequest } from 'next/server';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

type RouteContext = { params: Promise<{ path: string[] }> };

async function proxy(request: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  const origin = (process.env.API_ORIGIN || 'http://127.0.0.1:8000').replace(/\/$/, '');
  const destination = `${origin}/api/${path.map(encodeURIComponent).join('/')}${request.nextUrl.search}`;
  const headers = new Headers();
  const contentType = request.headers.get('content-type');
  const accept = request.headers.get('accept');
  const resumeName = request.headers.get('x-resume-name');
  if (contentType) headers.set('content-type', contentType);
  if (accept) headers.set('accept', accept);
  if (resumeName) headers.set('x-resume-name', resumeName);

  try {
    const response = await fetch(destination, {
      method: request.method,
      headers,
      body: request.method === 'GET' || request.method === 'HEAD' ? undefined : await request.arrayBuffer(),
      cache: 'no-store',
      signal: request.signal,
    });
    const resultHeaders = new Headers({ 'cache-control': 'no-store' });
    const resultType = response.headers.get('content-type');
    if (resultType) resultHeaders.set('content-type', resultType);
    return new Response(response.body, { status: response.status, headers: resultHeaders });
  } catch {
    return Response.json({ detail: 'Rolewatch API is unavailable' }, { status: 502, headers: { 'cache-control': 'no-store' } });
  }
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
