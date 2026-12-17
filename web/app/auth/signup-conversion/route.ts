import { type NextRequest, NextResponse } from 'next/server';
import {
  googleAdsClickCookie,
  googleAdsScript,
  googleAdsSignupCookie,
  googleAdsSignupPath,
  googleAdsSignupSettings,
} from '../../../lib/google-ads';

export function GET(request: NextRequest) {
  const headers = { 'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer' };
  const googleAds = googleAdsSignupSettings();
  const signup = request.cookies.get(googleAdsSignupCookie)?.value;
  if (!googleAds || (signup !== '1' && signup !== 'review')) {
    return NextResponse.redirect(new URL('/inbox', request.url), { headers });
  }

  // Keep the Google script on a document that contains no account or workspace data.
  const destination = signup === 'review' ? '/preview?review=1' : '/inbox';
  const response = new NextResponse(
    `<!doctype html><html><head><meta charset="utf-8"><title>Rolewatch</title>
    <meta http-equiv="refresh" content="2;url=${destination}"></head>
    <body><a href="${destination}">Rolewatch</a><script>${googleAdsScript(googleAds, true)}</script></body></html>`,
    { headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8' } },
  );
  response.cookies.set(googleAdsSignupCookie, '', { maxAge: 0, path: googleAdsSignupPath });
  response.cookies.set(googleAdsClickCookie, '', { maxAge: 0, path: '/' });
  return response;
}
