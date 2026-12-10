import { analyticsOptOutKey } from './public-site';

export const googleAdsClickCookie = 'rolewatch-google-ad-click';
export const googleAdsSignupCookie = 'rolewatch-google-signup';
export const googleAdsSignupPath = '/auth/signup-conversion';

export function googleAdsSignupSettings() {
  const destination = process.env.GOOGLE_ADS_SIGNUP_DESTINATION;
  const tag = destination && /^(AW-\d+)\/[\w-]+$/.exec(destination)?.[1];
  return tag && destination ? { tag, destination } : undefined;
}

export function googleAdsScript(
  { tag, destination }: NonNullable<ReturnType<typeof googleAdsSignupSettings>>,
  signup = false,
) {
  return `(() => {
    let enabled = false;
    try { enabled = !localStorage.getItem(${JSON.stringify(analyticsOptOutKey)}); } catch {}
    if (!enabled) {
      ${signup ? "location.replace('/inbox');" : ''}
      return;
    }
    ${signup ? '' : `document.cookie = '${googleAdsClickCookie}=1; Max-Age=2592000; Path=/; SameSite=Lax' + (location.protocol === 'https:' ? '; Secure' : '');`}
    window.dataLayer = window.dataLayer || [];
    function gtag() { window.dataLayer.push(arguments); }
    gtag('js', new Date());
    gtag('config', ${JSON.stringify(tag)}, {
      send_page_view: false,
      allow_ad_personalization_signals: false,
    });
    ${
      signup
        ? `gtag('event', 'conversion', {
      send_to: ${JSON.stringify(destination)},
      event_callback: () => location.replace('/inbox'),
      event_timeout: 1000,
    });`
        : ''
    }
    const script = document.createElement('script');
    script.async = true;
    script.src = 'https://www.googletagmanager.com/gtag/js?id=' + ${JSON.stringify(tag)};
    document.head.append(script);
  })();`;
}
