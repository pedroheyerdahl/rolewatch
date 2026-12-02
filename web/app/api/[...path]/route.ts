import { withAuth } from '@workos-inc/authkit-nextjs';
import type { NextRequest } from 'next/server';
import { apiOrigin } from '../../../api-upstream';
import { pilotEnabled } from '../../../auth-mode';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

type RouteContext = { params: Promise<{ path: string[] }> };

async function proxy(request: NextRequest, context: RouteContext) {
  const requestId = crypto.randomUUID();
  const started = performance.now();
  let status = 500;
  let reason: string | undefined;
  let route = 'other';
  try {
    const { path } = await context.params;
    const groups = ['profile', 'runs', 'jobs', 'schedule', 'criteria', 'sources', 'companies', 'health', 'session', 'countries', 'screening-feedback'];
    if (groups.includes(path[0])) route = path[0];
    if (path[0] === 'profile' && path[1] === 'resume') route = 'profile/resume';
    if (path[0] === 'profile' && path[1] === 'work-suggestions') route = 'profile/work-suggestions';
    const destination = `${apiOrigin()}/api/${path.map(encodeURIComponent).join('/')}${request.nextUrl.search}`;
    const headers = new Headers({ 'x-request-id': requestId });
    const traceparent = request.headers.get('traceparent');
    if (traceparent && /^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$/.test(traceparent)) {
      headers.set('traceparent', traceparent);
      const tracestate = request.headers.get('tracestate');
      if (tracestate && tracestate.length <= 512) headers.set('tracestate', tracestate);
    }
    if (pilotEnabled()) {
      const session = await withAuth();
      if (!session.user) {
        status = 401;
        reason = 'unauthenticated';
        return Response.json({ detail: 'Sign in to Rolewatch' }, { status, headers: { 'cache-control': 'no-store', 'x-request-id': requestId } });
      }
      headers.set('authorization', `Bearer ${session.accessToken}`);
    }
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
      status = response.status;
      const resultHeaders = new Headers({ 'cache-control': 'no-store', 'x-request-id': requestId });
      const resultType = response.headers.get('content-type');
      if (resultType) resultHeaders.set('content-type', resultType);
      return new Response(response.body, { status: response.status, headers: resultHeaders });
    } catch {
      status = 502;
      reason = 'upstream_unavailable';
      return Response.json({ detail: 'Rolewatch API is unavailable' }, { status, headers: { 'cache-control': 'no-store', 'x-request-id': requestId } });
    }
  } catch {
    status = 500;
    reason = 'proxy_error';
    return Response.json({ detail: 'Rolewatch is unavailable' }, { status, headers: { 'cache-control': 'no-store', 'x-request-id': requestId } });
  } finally {
    console.log(JSON.stringify({ message: 'proxy_completed', level: status >= 500 ? 'error' : 'info',
      request_id: requestId, method: request.method, route, status, reason, duration_ms: Math.round(performance.now() - started) }));
  }
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
