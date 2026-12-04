'use client';

import { useEffect, useRef, useState, type ReactNode } from 'react';

const PHONE = '(max-width: 600px)';
const DARK = '(prefers-color-scheme: dark)';

export function Walkthrough({
  recording,
  label,
  posterAlt,
  videoLabel,
}: {
  recording: 'setup' | 'management';
  label: string;
  posterAlt: string;
  videoLabel: string;
}) {
  const frame = useRef<HTMLElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [control, setControl] = useState<'paused' | 'blocked'>();
  const [playing, setPlaying] = useState(false);
  const [clip, setClip] = useState<string>();
  const [reducedMotion, setReducedMotion] = useState(false);
  const [appearance, setAppearance] = useState<string>();
  const asset = recording === 'setup' ? '/landing/' : '/landing/management-';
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

    function updatePlayback() {
      setReducedMotion(motion.matches);
      if (document.hidden || motion.matches || (!inView && !clip)) {
        video.pause();
        if (motion.matches) setPlaying(false);
        return;
      }
      const dark = appearance === 'dark' || (appearance !== 'light' && theme.matches);
      const next = `${asset}${dark ? 'dark' : 'light'}-${narrow.matches ? 'phone' : 'desktop'}.mp4`;
      if (clip !== next) {
        video.pause();
        setPlaying(false);
        setClip(next);
        return;
      }
      if (!inView || control) {
        video.pause();
        return;
      }
      if (!video.paused) return;
      void video.play().catch((error: DOMException) => {
        if (active && error.name === 'NotAllowedError') setControl('blocked');
      });
    }

    const queries = [motion, theme, narrow];
    queries.forEach((query) => query.addEventListener('change', updatePlayback));
    document.addEventListener('visibilitychange', updatePlayback);
    const observer = new IntersectionObserver(
      ([entry]) => {
        inView = entry.intersectionRatio >= 0.35;
        updatePlayback();
      },
      { threshold: 0.35 },
    );
    observer.observe(media);
    return () => {
      observer.disconnect();
      active = false;
      queries.forEach((query) => query.removeEventListener('change', updatePlayback));
      document.removeEventListener('visibilitychange', updatePlayback);
    };
  }, [asset, clip, control]);

  useEffect(() => {
    const video = videoRef.current;
    return () => video?.pause();
  }, []);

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
        src={clip}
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
        onClick={() => {
          if (!control) {
            videoRef.current?.pause();
            setControl('paused');
          } else {
            void videoRef.current?.play().then(
              () => setControl(undefined),
              (error: DOMException) => {
                if (error.name === 'NotAllowedError') setControl('blocked');
              },
            );
          }
        }}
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
