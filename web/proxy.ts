import { createHash, timingSafeEqual } from 'node:crypto';
import { type NextRequest, NextResponse } from 'next/server';

function digest(value: string) {
  return createHash('sha256').update(value).digest();
}

export function proxy(request: NextRequest) {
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
