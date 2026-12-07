'use client';

import Script from 'next/script';
import { useEffect } from 'react';
import { brazilRemoteJobsGuidePath, signupCompletedCookie } from '../lib/public-site';

type LandingClick = 'invite-cta-clicked' | 'signup-cta-clicked';
const campaignKeys = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term'];
const signupCampaignKey = 'rolewatch-signup-campaign';

declare global {
  interface Window {
    umami?: { track: (event: string) => void };
  }
}

export function trackLandingEvent(event: LandingClick | 'invite-request-submitted') {
  window.umami?.track(event);
}

function rememberSignupCampaign() {
  const query = new URLSearchParams(location.search);
  const campaign = new URLSearchParams();
  for (const key of campaignKeys) {
    const value = query.get(key);
    if (value) campaign.set(key, value);
  }
  try {
    sessionStorage.setItem(signupCampaignKey, campaign.toString());
  } catch {
    // Signup tracking still works when the browser blocks storage.
  }
}

export function SignupConversion({ websiteId }: { websiteId: string }) {
  useEffect(() => {
    if (!document.cookie.split('; ').includes(`${signupCompletedCookie}=1`)) return;
    document.cookie = `${signupCompletedCookie}=; Max-Age=0; Path=/`;
    const url = new URL('/inbox', location.origin);
    try {
      url.search = sessionStorage.getItem(signupCampaignKey) ?? '';
      sessionStorage.removeItem(signupCampaignKey);
    } catch {
      // Send the conversion even when campaign storage is unavailable.
    }
    void fetch('https://gateway.umami.is/api/send', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'omit',
      referrerPolicy: 'no-referrer',
      keepalive: true,
      body: JSON.stringify({
        type: 'event',
        payload: {
          website: websiteId,
          hostname: location.hostname,
          url: url.pathname + url.search,
          language: navigator.language,
          screen: `${screen.width}x${screen.height}`,
          name: 'signup-completed',
        },
      }),
    }).catch(() => {});
  }, [websiteId]);
  return null;
}

export function LandingLink({
  href,
  event,
  className,
  children,
}: {
  href: string;
  event?: LandingClick;
  className?: string;
  children: string;
}) {
  // A full navigation keeps public tracking scripts out of the workspace.
  return (
    <a
      className={className}
      href={href}
      onClick={() => {
        if (event === 'signup-cta-clicked') rememberSignupCampaign();
        if (event) trackLandingEvent(event);
      }}
    >
      {children}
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
          const landing = url.pathname === '/' || url.pathname === ${JSON.stringify(brazilRemoteJobsGuidePath)};
          const inviteRequest = url.pathname === '/sign-in' &&
            payload.name === 'invite-request-submitted';
          if (!landing && !inviteRequest) return null;

          const campaign = new URLSearchParams();
          for (const key of ${JSON.stringify(campaignKeys)}) {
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
