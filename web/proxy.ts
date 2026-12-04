import { authkit, handleAuthkitProxy } from '@workos-inc/authkit-nextjs';
import { type NextRequest, NextResponse } from 'next/server';
import { pilotCallback, pilotEnabled } from './lib/auth-mode';

const WORKSPACE_QUERY_KEYS = [
  'view',
  'queue',
  'q',
  'sort',
  'title',
  'place',
  'status',
  'days',
  'pay',
  'eligibility',
  'onboarding',
];

export async function proxy(request: NextRequest) {
  const pilot = pilotEnabled();
  if (!pilot && process.env.RAILWAY_ENVIRONMENT_ID) {
    return new NextResponse('Rolewatch login is unavailable.', {
      status: 503,
      headers: { 'Cache-Control': 'no-store' },
    });
  }

  const path = request.nextUrl.pathname;
  if (request.method === 'GET' || request.method === 'HEAD') {
    if (path === '/privacy' || path === '/contact') {
      return NextResponse.next({ headers: { 'Cache-Control': 'no-cache' } });
    }
    if (path === '/icon.svg' || path.startsWith('/landing/')) return NextResponse.next();
    const workspaceLink =
      path === '/' && WORKSPACE_QUERY_KEYS.some((key) => request.nextUrl.searchParams.has(key));
    if (path === '/welcome' || workspaceLink) {
      const destination = new URL(
        workspaceLink ? '/app' : '/',
        pilot ? pilotCallback() : request.nextUrl.origin,
      );
      destination.search = request.nextUrl.search;
      const response = NextResponse.redirect(destination);
      response.headers.set('Cache-Control', 'no-store');
      return response;
    }
  }
  if (!pilot || path.startsWith('/_next/static/')) return NextResponse.next();
  const callback = pilotCallback();
  if (
    !['GET', 'HEAD', 'OPTIONS'].includes(request.method) &&
    request.headers.get('origin') !== callback.origin
  ) {
    return new NextResponse('Cross-origin writes are forbidden.', {
      status: 403,
      headers: { 'Cache-Control': 'no-store' },
    });
  }
  if (path === '/auth/callback') return NextResponse.next();
  const { session, headers } = await authkit(request, { redirectUri: callback.href });
  // API routes return their own 401 and use the verified session forwarded here.
  const pageNeedsSignIn =
    !path.startsWith('/api/') && path !== '/' && path !== '/sign-in' && path !== '/auth/start';
  const response = handleAuthkitProxy(
    request,
    headers,
    !session.user && pageNeedsSignIn ? { redirect: new URL('/sign-in', callback) } : undefined,
  );
  response.headers.set('Cache-Control', 'private, no-store');
  return response;
}
