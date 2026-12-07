'use client';

import Script from 'next/script';
import { useEffect } from 'react';
import {
  brazilRemoteJobsGuidePath,
  campaignKeys,
  campaignQuery,
  signupCompletedCookie,
  signupEntryParam,
} from '../lib/public-site';

type LandingClick = 'invite-cta-clicked' | 'signup-cta-clicked';
const signupCampaignKey = 'rolewatch-signup-campaign';
const guideReceiptPrefix = 'rolewatch-brazil-guide:';
const guideReceiptLifetime = 60 * 60 * 1000;

declare global {
  interface Window {
    umami?: { track: (event: string) => void };
  }
}

export function trackLandingEvent(event: LandingClick | 'invite-request-submitted') {
  window.umami?.track(event);
}

function sendUmamiEvent(website: string, url: string, name?: string) {
  return fetch('https://gateway.umami.is/api/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'omit',
    referrerPolicy: 'no-referrer',
    keepalive: true,
    signal: AbortSignal.timeout?.(8000),
    body: JSON.stringify({
      type: 'event',
      payload: {
        website,
        hostname: location.hostname,
        url,
        language: navigator.language,
        screen: `${screen.width}x${screen.height}`,
        name,
      },
    }),
  }).catch(() => undefined);
}

function saveGuideReceipt(key: string, step: 'view' | 'click') {
  try {
    const now = Date.now();
    for (const receipt of Object.keys(localStorage)) {
      if (!receipt.startsWith(guideReceiptPrefix)) continue;
      const createdAt = Number(localStorage.getItem(receipt)?.split(':')[0]);
      if (createdAt < now - guideReceiptLifetime) localStorage.removeItem(receipt);
    }
    localStorage.setItem(key, `${now}:${step}`);
  } catch {
    // Analytics can proceed when the browser blocks storage.
  }
}

function trackBrazilGuide(websiteId: string, campaign: string, visit: string, signup: boolean) {
  const url = campaign ? `${brazilRemoteJobsGuidePath}?${campaign}` : brazilRemoteJobsGuidePath;
  const receipt = guideReceiptPrefix + visit;

  async function record() {
    let step: string | undefined;
    try {
      const [createdAt, savedStep] = localStorage.getItem(receipt)?.split(':') ?? [];
      if (Date.now() - Number(createdAt) <= guideReceiptLifetime) step = savedStep;
    } catch {
      // A registration can provide the guide view when no receipt is available.
    }
    if (step === 'click') return;
    if (!step) {
      if (!(await sendUmamiEvent(websiteId, url))?.ok) return;
      saveGuideReceipt(receipt, 'view');
    }
    if (signup && (await sendUmamiEvent(websiteId, url, 'brazil-guide-signup-clicked'))?.ok) {
      saveGuideReceipt(receipt, 'click');
    }
  }

  // The guide and registration can run in different tabs. Serialize them per guide visit.
  return (navigator.locks?.request(receipt, record) ?? record()).catch(() => {});
}

export function BrazilGuideView({
  websiteId,
  campaign,
  visit,
}: {
  websiteId: string;
  campaign: string;
  visit: string;
}) {
  useEffect(() => {
    void trackBrazilGuide(websiteId, campaign, visit, false);
  }, [campaign, visit, websiteId]);
  return null;
}

export function SignupAttribution({
  websiteId,
  campaign,
  guideVisit,
}: {
  websiteId: string;
  campaign: string;
  guideVisit?: string;
}) {
  useEffect(() => {
    try {
      const entry = new URLSearchParams(campaign);
      if (guideVisit) entry.set(signupEntryParam, guideVisit);
      sessionStorage.setItem(signupCampaignKey, entry.toString());
    } catch {
      // The signup form is independent of analytics storage.
    }
    if (guideVisit) void trackBrazilGuide(websiteId, campaign, guideVisit, true);
  }, [campaign, guideVisit, websiteId]);
  return null;
}

export function SignupConversion({ websiteId }: { websiteId: string }) {
  useEffect(() => {
    if (!document.cookie.split('; ').includes(`${signupCompletedCookie}=1`)) return;
    document.cookie = `${signupCompletedCookie}=; Max-Age=0; Path=/`;
    const url = new URL('/inbox', location.origin);
    let visit: string | null = null;
    try {
      const entry = new URLSearchParams(sessionStorage.getItem(signupCampaignKey) ?? '');
      visit = entry.get(signupEntryParam);
      url.search = campaignQuery(entry).toString();
      sessionStorage.removeItem(signupCampaignKey);
    } catch {
      // Send the conversion even when campaign storage is unavailable.
    }
    const record = () => sendUmamiEvent(websiteId, url.pathname + url.search, 'signup-completed');
    // Resume a click still in flight when signup left the registration page.
    if (visit) void trackBrazilGuide(websiteId, url.search.slice(1), visit, true).then(record);
    else void record();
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
      onClick={event ? () => trackLandingEvent(event) : undefined}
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
          const landing = url.pathname === '/';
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
