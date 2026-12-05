'use client';

import Script from 'next/script';

declare global {
  interface Window {
    umami?: { track: (event: string) => void };
  }
}

export function trackLandingEvent(event: 'invite-cta-clicked' | 'invite-request-submitted') {
  window.umami?.track(event);
}

export function LandingAction({
  href,
  requestingInvite,
}: {
  href: string;
  requestingInvite: boolean;
}) {
  return (
    <a
      className="button-link"
      href={href}
      onClick={requestingInvite ? () => trackLandingEvent('invite-cta-clicked') : undefined}
    >
      {requestingInvite ? 'Request an invite' : 'Find my matches'}
    </a>
  );
}

export function LandingAnalytics({ websiteId }: { websiteId?: string }) {
  if (!websiteId) return null;

  return (
    <>
      <Script id="umami-landing-config">{`
        window.umamiFilterLanding = function (type, payload) {
          if (type !== 'event') return null;

          const url = new URL(payload.url, location.origin);
          const landing = url.pathname === '/';
          const inviteRequest = url.pathname === '/sign-in' &&
            payload.name === 'invite-request-submitted';
          if (!landing && !inviteRequest) return null;

          const campaign = new URLSearchParams();
          for (const key of ['utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term']) {
            const value = url.searchParams.get(key);
            if (value) campaign.set(key, value);
          }
          url.search = campaign.toString();
          url.hash = '';
          let referrer = '';
          try {
            referrer = new URL(payload.referrer).origin;
          } catch {
            // An absent or invalid referrer should not discard the event.
          }
          return { ...payload, url: url.href, referrer };
        };
      `}</Script>
      <Script
        src="https://cloud.umami.is/script.js"
        data-website-id={websiteId}
        data-before-send="umamiFilterLanding"
      />
    </>
  );
}
