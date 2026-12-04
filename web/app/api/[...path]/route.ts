import { withAuth } from '@workos-inc/authkit-nextjs';
import type { NextRequest } from 'next/server';
import { apiOrigin } from '../../../lib/api-upstream';
import { pilotEnabled } from '../../../lib/auth-mode';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

type RouteContext = { params: Promise<{ path: string[] }> };

const MAX_RESUME_BYTES = 5 * 1024 * 1024;

async function proxy(request: NextRequest, context: RouteContext) {
  const requestId = crypto.randomUUID();
  const responseHeaders = { 'cache-control': 'no-store', 'x-request-id': requestId };
  const started = performance.now();
  let status = 500;
  let reason: string | undefined;
  let route = 'other';
  try {
    const { path } = await context.params;
    const groups = [
      'profile',
      'runs',
      'jobs',
      'schedule',
      'criteria',
      'sources',
      'companies',
      'health',
      'session',
      'countries',
      'screening-feedback',
      'stats',
    ];
    if (groups.includes(path[0])) route = path[0];
    if (path[0] === 'profile' && path[1] === 'resume') route = 'profile/resume';
    if (path[0] === 'profile' && path[1] === 'work-suggestions') route = 'profile/work-suggestions';
    const upstreamPath = path.map(encodeURIComponent).join('/');
    const destination = `${apiOrigin()}/api/${upstreamPath}${request.nextUrl.search}`;
    const headers = new Headers({ 'x-request-id': requestId });
    if (pilotEnabled()) {
      const session = await withAuth();
      if (!session.user) {
        status = 401;
        reason = 'unauthenticated';
        return Response.json(
          { detail: 'Sign in to Rolewatch' },
          { status, headers: responseHeaders },
        );
      }
      headers.set('authorization', `Bearer ${session.accessToken}`);
    }
    if (
      request.method === 'POST' &&
      upstreamPath === 'profile/resume/preview' &&
      Number(request.headers.get('content-length')) > MAX_RESUME_BYTES
    ) {
      status = 413;
      reason = 'resume_too_large';
      return Response.json(
        { detail: 'Choose a résumé file that is 5 MB or smaller.' },
        { status, headers: responseHeaders },
      );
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
        body:
          request.method === 'GET' || request.method === 'HEAD'
            ? undefined
            : await request.arrayBuffer(),
        cache: 'no-store',
        signal: request.signal,
      });
      status = response.status;
      const resultHeaders = new Headers(responseHeaders);
      const resultType = response.headers.get('content-type');
      if (resultType) resultHeaders.set('content-type', resultType);
      return new Response(response.body, { status: response.status, headers: resultHeaders });
    } catch {
      if (request.signal.aborted) {
        status = 499;
        reason = 'request_aborted';
        return new Response(null, { status, headers: responseHeaders });
      }
      status = 502;
      reason = 'upstream_unavailable';
      return Response.json(
        { detail: 'Rolewatch API is unavailable' },
        { status, headers: responseHeaders },
      );
    }
  } catch {
    status = 500;
    reason = 'proxy_error';
    return Response.json(
      { detail: 'Rolewatch is unavailable' },
      { status, headers: responseHeaders },
    );
  } finally {
    console.log(
      JSON.stringify({
        message: 'proxy_completed',
        level: status >= 500 ? 'error' : 'info',
        request_id: requestId,
        method: request.method,
        route,
        status,
        reason,
        duration_ms: Math.round(performance.now() - started),
      }),
    );
  }
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
