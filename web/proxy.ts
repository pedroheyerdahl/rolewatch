import { authkit, handleAuthkitProxy } from '@workos-inc/authkit-nextjs';
import { type NextRequest, NextResponse } from 'next/server';
import { pilotCallback, pilotEnabled } from './auth-mode';

export async function proxy(request: NextRequest) {
  if (!pilotEnabled()) {
    if (!process.env.RAILWAY_ENVIRONMENT_ID) return NextResponse.next();
    return new NextResponse('Rolewatch login is unavailable.', {
      status: 503,
      headers: { 'Cache-Control': 'no-store' },
    });
  }

  const path = request.nextUrl.pathname;
  if (path.startsWith('/_next/static/')) return NextResponse.next();
  const callback = pilotCallback();
  if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method) && request.headers.get('origin') !== callback.origin) {
    return new NextResponse('Cross-origin writes are forbidden.', { status: 403, headers: { 'Cache-Control': 'no-store' } });
  }
  if (path === '/auth/callback') return NextResponse.next();
  const { session, headers } = await authkit(request, { redirectUri: callback.href });
  // API routes return their own 401 and use the verified session forwarded here.
  const pageNeedsSignIn = !path.startsWith('/api/') && path !== '/welcome' && path !== '/sign-in' && path !== '/auth/start';
  const entry = path === '/' && !request.nextUrl.search ? '/welcome' : '/sign-in';
  const response = handleAuthkitProxy(request, headers, !session.user && pageNeedsSignIn
    ? { redirect: new URL(entry, callback) } : undefined);
  response.headers.set('Cache-Control', 'private, no-store');
  return response;
}
