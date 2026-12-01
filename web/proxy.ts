import { createHash, timingSafeEqual } from 'node:crypto';
import { authkit, handleAuthkitProxy } from '@workos-inc/authkit-nextjs';
import { type NextRequest, NextResponse } from 'next/server';
import { pilotCallback, pilotEnabled } from './auth-mode';

function digest(value: string) {
  return createHash('sha256').update(value).digest();
}

export async function proxy(request: NextRequest) {
  if (pilotEnabled()) {
    const path = request.nextUrl.pathname;
    if (path.startsWith('/_next/static/') || path === '/_next/image') return NextResponse.next();
    const callback = pilotCallback();
    if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method) && request.headers.get('origin') !== callback.origin) {
      return new NextResponse('Cross-origin writes are forbidden.', { status: 403, headers: { 'Cache-Control': 'no-store' } });
    }
    if (path === '/auth/callback') return NextResponse.next();
    const { session, headers } = await authkit(request, { redirectUri: callback.href });
    const publicPage = path === '/sign-in' || path === '/auth/start';
    if (!session.user && path.startsWith('/api/')) {
      return NextResponse.json({ detail: 'Sign in to Rolewatch' }, { status: 401, headers: { 'Cache-Control': 'no-store' } });
    }
    const response = handleAuthkitProxy(request, headers, !session.user && !publicPage
      ? { redirect: new URL('/sign-in', callback) } : undefined);
    response.headers.set('Cache-Control', 'private, no-store');
    return response;
  }

  const password = process.env.ROLEWATCH_WEB_PASSWORD;
  const onRailway = Boolean(process.env.RAILWAY_ENVIRONMENT_ID);
  if (!password) {
    if (!onRailway) return NextResponse.next();
    return new NextResponse('Rolewatch login is unavailable.', {
      status: 503,
      headers: { 'Cache-Control': 'no-store' },
    });
  }

  const expected = Buffer.from(`rolewatch:${password}`).toString('base64');
  const provided = request.headers.get('authorization')?.match(/^Basic (\S+)$/i)?.[1] ?? '';
  if (!timingSafeEqual(digest(provided), digest(expected))) {
    return new NextResponse('Sign in to Rolewatch.', {
      status: 401,
      headers: {
        'Cache-Control': 'no-store',
        'WWW-Authenticate': 'Basic realm="Rolewatch", charset="UTF-8"',
      },
    });
  }

  if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method)) {
    const origin = request.headers.get('origin');
    const fetchSite = request.headers.get('sec-fetch-site');
    const protocol = onRailway ? 'https:' : request.nextUrl.protocol;
    const expectedOrigin = `${protocol}//${request.headers.get('host')}`;
    if ((origin && origin !== expectedOrigin) || (fetchSite && !['same-origin', 'none'].includes(fetchSite))) {
      return new NextResponse('Cross-origin writes are forbidden.', { status: 403 });
    }
  }

  return NextResponse.next({ headers: { 'Cache-Control': 'private, no-store' } });
}
