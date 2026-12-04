'use client';

import Image from 'next/image';
import { type MouseEvent, useRef, useState } from 'react';
import googleMark from './google-g.png';

export function GoogleSignIn({ href }: { href: string }) {
  const pending = useRef<{
    popup: Window;
    channel: BroadcastChannel;
    completing: boolean;
  } | null>(null);
  const [phase, setPhase] = useState<'idle' | 'choosing' | 'finishing'>('idle');

  function startChooser() {
    const previous = pending.current;
    if (previous?.completing) return false;
    const popup = window.open('about:blank', '_blank', 'popup,width=540,height=680');
    if (!popup && !previous) return false;

    previous?.channel.close();
    previous?.popup.close();
    if (!popup) {
      window.location.assign(href);
      return true;
    }

    const id = crypto.randomUUID();
    const url = new URL(href, window.location.origin);
    url.searchParams.set('popup', id);
    const channel = new BroadcastChannel(`rolewatch-auth-${id}`);
    const attempt = { popup, channel, completing: false };
    channel.onmessage = async ({ data }: MessageEvent<unknown>) => {
      if (pending.current !== attempt || attempt.completing || typeof data !== 'string') return;
      const body = new URLSearchParams(data);
      if (!body.get('state')?.endsWith(`.${id}`)) return;
      attempt.completing = true;
      setPhase('finishing');

      const result: { path: string; restarting: boolean } | null = await fetch('/auth/callback', {
        method: 'POST',
        body,
      })
        .then((response) => (response.ok ? response.json() : null))
        .catch(() => null);
      if (result?.restarting) {
        attempt.completing = false;
        setPhase('choosing');
        channel.postMessage(result.path);
        return;
      }
      channel.postMessage(null);
      channel.close();
      window.location.assign(result?.path ?? '/sign-in?problem=session');
    };

    pending.current = attempt;
    setPhase('choosing');
    popup.opener = null;
    popup.location.replace(url);
    return true;
  }

  function openChooser(event: MouseEvent<HTMLAnchorElement>) {
    if (
      event.altKey ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      !window.matchMedia('(pointer: fine)').matches ||
      !('BroadcastChannel' in window)
    ) {
      return;
    }

    if (pending.current) {
      event.preventDefault();
      pending.current.popup.focus();
      return;
    }
    if (startChooser()) event.preventDefault();
  }

  return (
    <>
      <a className="button-link google-sign-in" href={href} onClick={openChooser}>
        <Image src={googleMark} width={20} height={20} alt="" unoptimized />
        Continue with Google
      </a>
      {phase !== 'idle' && (
        <button
          type="button"
          className="button-link quiet"
          disabled={phase === 'finishing'}
          onClick={startChooser}
        >
          Start Google sign-in again
        </button>
      )}
    </>
  );
}
