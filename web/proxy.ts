import { authkit, handleAuthkitProxy } from '@workos-inc/authkit-nextjs';
import { type NextRequest, NextResponse } from 'next/server';
import { pilotCallback, pilotEnabled, workosSessionCookieName } from './lib/auth-mode';
import { findGuideEdition } from './lib/guides';
import { localeCookie, localeCookieHeader, readLocale, type Locale } from './lib/locale';
import { guidesPath, landingPaths } from './lib/public-site';

const publicAuthPaths: readonly string[] = [
  ...Object.values(landingPaths),
  '/sign-in',
  '/auth/start',
  '/preview',
  '/preview/matches',
  '/preview/resume',
];

const landingLocales = new Map<string, Locale | undefined>(
  Object.entries(landingPaths).map(([locale, path]) => [path, readLocale(locale)]),
);

export async function proxy(request: NextRequest) {
  const pilot = pilotEnabled();
  if (!pilot && process.env.RAILWAY_ENVIRONMENT_ID) {
    return new NextResponse('Rolewatch login is unavailable.', {
      status: 503,
      headers: { 'Cache-Control': 'no-store' },
    });
  }

  const path = request.nextUrl.pathname;
  const guide = path.startsWith(`${guidesPath}/`);
  const publicInfo =
    path === '/privacy' ||
    path === '/contact' ||
    path === '/crawler' ||
    path === guidesPath ||
    guide;
  // Only a first document visit can initialize a browser preference.
  const initializeLocale =
    request.method === 'GET' &&
    request.headers.get('sec-fetch-mode') === 'navigate' &&
    !readLocale(request.cookies.get(localeCookie)?.value);
  const documentLocale = initializeLocale
    ? guide
      ? findGuideEdition(path)?.guide.language
      : landingLocales.get(path)
    : undefined;
  function rememberDocumentLocale(response: NextResponse) {
    if (documentLocale) {
      response.headers.append(
        'Set-Cookie',
        localeCookieHeader(documentLocale, request.nextUrl.protocol === 'https:'),
      );
      response.headers.set('Cache-Control', 'private, no-store');
    }
    return response;
  }

  if (request.method === 'GET' || request.method === 'HEAD') {
    if (publicInfo && (!pilot || !request.cookies.has(workosSessionCookieName))) {
      return rememberDocumentLocale(
        NextResponse.next({ headers: { 'Cache-Control': 'private, no-cache' } }),
      );
    }
    if (
      path === '/icon.svg' ||
      path === '/robots.txt' ||
      path === '/sitemap.xml' ||
      path === '/.well-known/http-message-signatures-directory' ||
      path.startsWith('/landing/')
    ) {
      return NextResponse.next();
    }
  }
  if (!pilot || path.startsWith('/_next/static/'))
    return rememberDocumentLocale(NextResponse.next());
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
    !path.startsWith('/api/') && !publicInfo && !publicAuthPaths.includes(path);
  const response = handleAuthkitProxy(
    request,
    headers,
    !session.user && pageNeedsSignIn ? { redirect: new URL('/sign-in', callback) } : undefined,
  );
  response.headers.set('Cache-Control', 'private, no-store');
  return rememberDocumentLocale(response);
}
