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
  if (!googleAds || request.cookies.get(googleAdsSignupCookie)?.value !== '1') {
    return NextResponse.redirect(new URL('/inbox', request.url), { headers });
  }

  // Keep the Google script on a document that contains no account or workspace data.
  const response = new NextResponse(
    `<!doctype html><html><head><meta charset="utf-8"><title>Rolewatch</title>
    <meta http-equiv="refresh" content="2;url=/inbox"></head>
    <body><a href="/inbox">Rolewatch</a><script>${googleAdsScript(googleAds, true)}</script></body></html>`,
    { headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8' } },
  );
  response.cookies.set(googleAdsSignupCookie, '', { maxAge: 0, path: googleAdsSignupPath });
  response.cookies.set(googleAdsClickCookie, '', { maxAge: 0, path: '/' });
  return response;
}
