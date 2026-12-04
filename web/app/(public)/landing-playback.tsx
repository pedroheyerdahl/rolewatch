'use client';

import { useEffect, useRef, useState, type ReactNode } from 'react';

const PHONE = '(max-width: 600px)';
const DARK = '(prefers-color-scheme: dark)';
type PlaybackControl = 'paused' | 'blocked';

export function Walkthrough({
  recording,
  label,
  posterAlt,
  videoLabel,
}: {
  recording: 'setup' | 'management' | 'stats';
  label: string;
  posterAlt: string;
  videoLabel: string;
}) {
  const frame = useRef<HTMLElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const togglePlayback = useRef<(() => void) | null>(null);
  const [control, renderControl] = useState<PlaybackControl>();
  const [playing, setPlaying] = useState(false);
  const [reducedMotion, setReducedMotion] = useState(false);
  const [appearance, setAppearance] = useState<string>();
  const asset = recording === 'setup' ? '/landing/' : `/landing/${recording}-`;
  const poster = (variant: string) =>
    `${asset}${variant}${recording === 'setup' ? '-poster' : ''}.webp`;

  useEffect(() => {
    const motion = matchMedia('(prefers-reduced-motion: reduce)');
    const theme = matchMedia(DARK);
    const narrow = matchMedia(PHONE);
    const media = frame.current!;
    const video = videoRef.current!;
    const appearance = document.documentElement.dataset.appearance;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- The browser restores the selected theme before hydration.
    setAppearance(appearance);
    let inView = false;
    let active = true;
    let currentControl: PlaybackControl | undefined;

    function updateControl(next: PlaybackControl | undefined) {
      currentControl = next;
      renderControl(next);
    }

    function updatePlayback(manualControl?: PlaybackControl) {
      if (!active) return;
      const motionAllowed = !document.hidden && !motion.matches;
      setReducedMotion(motion.matches);
      if (motion.matches) setPlaying(false);
      if (motionAllowed && (inView || manualControl || video.hasAttribute('src'))) {
        const dark = appearance === 'dark' || (appearance !== 'light' && theme.matches);
        const next = `${asset}${dark ? 'dark' : 'light'}-${narrow.matches ? 'phone' : 'desktop'}.mp4`;
        if (video.getAttribute('src') !== next) {
          setPlaying(false);
          video.src = next;
        }
      }
      if (!motionAllowed || (!inView && !manualControl) || currentControl) {
        if (!video.paused) video.pause();
        return;
      }
      if (!video.paused) return;
      const source = video.src;
      void video.play().catch((error: DOMException) => {
        if (!active || currentControl || video.src !== source || error.name === 'AbortError')
          return;
        if (error.name === 'NotAllowedError') updateControl('blocked');
        else if (manualControl) updateControl(manualControl);
      });
    }

    const refreshPlayback = () => updatePlayback();
    togglePlayback.current = () => {
      const previous = currentControl;
      updateControl(previous ? undefined : 'paused');
      updatePlayback(previous);
    };
    const queries = [motion, theme, narrow];
    queries.forEach((query) => query.addEventListener('change', refreshPlayback));
    document.addEventListener('visibilitychange', refreshPlayback);
    const observer = new IntersectionObserver(
      ([entry]) => {
        inView = entry.intersectionRatio >= 0.35;
        updatePlayback();
      },
      { threshold: 0.35 },
    );
    observer.observe(media);
    return () => {
      active = false;
      observer.disconnect();
      queries.forEach((query) => query.removeEventListener('change', refreshPlayback));
      document.removeEventListener('visibilitychange', refreshPlayback);
      togglePlayback.current = null;
      if (!video.paused) video.pause();
    };
  }, [asset]);

  return (
    <figure ref={frame} className="demo-media" aria-label={label} data-playing={playing}>
      <picture>
        <source
          media={
            appearance === 'light'
              ? 'not all'
              : appearance === 'dark'
                ? PHONE
                : `${PHONE} and ${DARK}`
          }
          srcSet={poster('dark-phone')}
        />
        <source media={PHONE} srcSet={poster('light-phone')} />
        <source
          media={
            appearance === 'light' ? 'not all' : appearance === 'dark' ? 'all' : `all and ${DARK}`
          }
          srcSet={poster('dark-desktop')}
        />
        <img alt={posterAlt} src={poster('light-desktop')} />
      </picture>
      <video
        ref={videoRef}
        muted
        loop
        playsInline
        preload="none"
        aria-label={videoLabel}
        onPlaying={() => setPlaying(!matchMedia('(prefers-reduced-motion: reduce)').matches)}
      />
      <button
        className="demo-toggle"
        type="button"
        aria-label={
          control === 'blocked'
            ? 'Play walkthrough'
            : control === 'paused'
              ? 'Resume walkthrough'
              : 'Pause walkthrough'
        }
        hidden={reducedMotion || (!playing && !control)}
        onClick={() => togglePlayback.current?.()}
      />
    </figure>
  );
}

export function SearchFlowMotion({ children, label }: { children: ReactNode; label: string }) {
  const graph = useRef<HTMLElement>(null);
  const [inView, setInView] = useState(false);
  useEffect(() => {
    const observer = new IntersectionObserver(([entry]) => setInView(entry.isIntersecting));
    observer.observe(graph.current!);
    return () => observer.disconnect();
  }, []);
  return (
    <figure ref={graph} className={`engine-flow${inView ? ' in-view' : ''}`} aria-label={label}>
      {children}
    </figure>
  );
}
