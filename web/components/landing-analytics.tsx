'use client';

import Script from 'next/script';
import type { ReactNode } from 'react';
import { useEffect, useState } from 'react';
import {
  analyticsOptOutKey,
  campaignKeys,
  campaignQuery,
  landingPaths,
  parseGuideSignupEntry,
  signupCompletedCookie,
  signupEntryParam,
} from '../lib/public-site';

type LandingClick = 'invite-cta-clicked' | 'preview-cta-clicked' | 'signup-cta-clicked';
type GuideVisit = NonNullable<ReturnType<typeof parseGuideSignupEntry>>;
const signupCampaignKey = 'rolewatch-signup-campaign';
const guideReceiptPrefix = 'rolewatch-guide:';
const guideReceiptLifetime = 60 * 60 * 1000;

declare global {
  interface Window {
    umami?: { track: (event: string) => void };
    analyticsChoice?: 'on' | 'off';
  }
}

export function trackLandingEvent(event: LandingClick | 'invite-request-submitted') {
  window.umami?.track(event);
}

// Umami's own opt-out flag (https://docs.umami.is/docs/exclude-my-own-visits).
function umamiDisabled() {
  try {
    return Boolean(localStorage.getItem(analyticsOptOutKey));
  } catch {
    return false;
  }
}

function sendUmamiEvent(
  website: string,
  url: string,
  name?: string,
  guide?: string,
): Promise<Response | undefined> {
  // A skipped event counts as not delivered, so no guide receipt is saved for it.
  if (umamiDisabled()) return Promise.resolve(undefined);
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
        data: guide ? { guide } : undefined,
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

function trackGuide(websiteId: string, campaign: string, guide: GuideVisit, signup: boolean) {
  const url = campaign ? `${guide.path}?${campaign}` : guide.path;
  const receipt = guideReceiptPrefix + guide.entry;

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
    if (signup && (await sendUmamiEvent(websiteId, url, 'guide-signup-clicked', guide.path))?.ok) {
      saveGuideReceipt(receipt, 'click');
    }
  }

  // The guide and registration can run in different tabs. Serialize them per guide visit.
  return (navigator.locks?.request(receipt, record) ?? record()).catch(() => {});
}

export function GuideView({
  websiteId,
  campaign,
  guide,
}: {
  websiteId: string;
  campaign: string;
  guide: GuideVisit;
}) {
  useEffect(() => {
    void trackGuide(websiteId, campaign, guide, false);
  }, [campaign, guide, websiteId]);
  return null;
}

export function GuidePreviewLink({
  preview,
  children,
}: {
  preview?: { href: string; websiteId?: string; guide: string; campaign: string };
  children: ReactNode;
}) {
  if (!preview) return null;
  const { href, websiteId, guide, campaign } = preview;
  return (
    <a
      href={href}
      onClick={() => {
        if (websiteId) {
          const url = campaign ? `${guide}?${campaign}` : guide;
          void sendUmamiEvent(websiteId, url, 'guide-preview-clicked', guide);
        }
      }}
    >
      {children}
    </a>
  );
}

export function SignupAttribution({
  websiteId,
  campaign,
  guideVisit,
  explicitEntry,
}: {
  websiteId: string;
  campaign: string;
  guideVisit?: GuideVisit;
  explicitEntry: boolean;
}) {
  useEffect(() => {
    try {
      // Generic signup links can carry the same campaign after a guide or auth detour.
      if (!explicitEntry) {
        const previous = new URLSearchParams(sessionStorage.getItem(signupCampaignKey) ?? '');
        if (campaignQuery(previous).toString() === campaign) return;
      }
      const entry = new URLSearchParams(campaign);
      if (guideVisit) entry.set(signupEntryParam, guideVisit.entry);
      sessionStorage.setItem(signupCampaignKey, entry.toString());
    } catch {
      // The signup form is independent of analytics storage.
    }
    if (guideVisit) void trackGuide(websiteId, campaign, guideVisit, true);
  }, [campaign, explicitEntry, guideVisit, websiteId]);
  return null;
}

export function SignupConversion({ websiteId }: { websiteId: string }) {
  useEffect(() => {
    if (!document.cookie.split('; ').includes(`${signupCompletedCookie}=1`)) return;
    document.cookie = `${signupCompletedCookie}=; Max-Age=0; Path=/`;
    const url = new URL('/inbox', location.origin);
    let guide: GuideVisit | undefined;
    try {
      const entry = new URLSearchParams(sessionStorage.getItem(signupCampaignKey) ?? '');
      guide = parseGuideSignupEntry(entry.get(signupEntryParam));
      url.search = campaignQuery(entry).toString();
      sessionStorage.removeItem(signupCampaignKey);
    } catch {
      // Send the conversion even when campaign storage is unavailable.
    }
    const record = () =>
      sendUmamiEvent(websiteId, url.pathname + url.search, 'signup-completed', guide?.path);
    // Resume a click still in flight when signup left the registration page.
    if (guide) void trackGuide(websiteId, url.search.slice(1), guide, true).then(record);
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

// Confirms the ?analytics=on|off link, which otherwise just shows the landing page.
function AnalyticsChoiceNotice({ messages }: { messages: { off: string; on: string } }) {
  const [choice, setChoice] = useState<'on' | 'off'>();
  useEffect(() => {
    const read = () => setChoice(window.analyticsChoice);
    read();
    window.addEventListener('analytics-choice', read);
    return () => window.removeEventListener('analytics-choice', read);
  }, []);
  return choice ? (
    <p className="notice" role="status">
      {messages[choice]}
    </p>
  ) : null;
}

export function LandingAnalytics({
  websiteId,
  messages,
}: {
  websiteId?: string;
  messages?: { off: string; on: string };
}) {
  if (!websiteId && !messages) return null;

  return (
    <>
      {messages && <AnalyticsChoiceNotice messages={messages} />}
      <Script id="umami-landing-config">{`
        // Opt a browser out of (or back into) analytics: /?analytics=off or /?analytics=on.
        try {
          const choice = new URLSearchParams(location.search).get('analytics');
          if (choice === 'off') localStorage.setItem(${JSON.stringify(analyticsOptOutKey)}, '1');
          if (choice === 'on') localStorage.removeItem(${JSON.stringify(analyticsOptOutKey)});
          if (choice === 'off' || choice === 'on') {
            const clean = new URL(location.href);
            clean.searchParams.delete('analytics');
            history.replaceState(history.state, '', clean);
            window.analyticsChoice = choice;
            window.dispatchEvent(new Event('analytics-choice'));
          }
        } catch {
          // Storage can be blocked; analytics then stays as the browser allows.
        }
        window.umamiFilterLanding = function (type, payload) {
          if (type !== 'event') return null;

          const url = new URL(payload.url, location.origin);
          const landing = ${JSON.stringify(Object.values(landingPaths))}.includes(url.pathname);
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
      {websiteId && (
        <Script
          src="https://cloud.umami.is/script.js"
          data-website-id={websiteId}
          data-before-send="umamiFilterLanding"
        />
      )}
    </>
  );
}
