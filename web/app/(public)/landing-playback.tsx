'use client';

import { useEffect, useRef } from 'react';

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
  const asset = recording === 'setup' ? '/landing/' : '/landing/management-';
  const poster = (variant: string) =>
    `${asset}${variant}${recording === 'setup' ? '-poster' : ''}.webp`;

  useEffect(() => {
    const motion = matchMedia('(prefers-reduced-motion: reduce)');
    const theme = matchMedia(DARK);
    const narrow = matchMedia(PHONE);
    const media = frame.current!;
    const video = media.querySelector('video')!;
    const pause = media.querySelector('button')!;
    const appearance = document.documentElement.dataset.appearance;
    if (appearance === 'light' || appearance === 'dark') {
      for (const source of media.querySelectorAll<HTMLSourceElement>('source[data-dark-media]')) {
        source.media = appearance === 'light' ? 'not all' : source.dataset.darkMedia!;
      }
    }
    let inView = false;
    let control: 'playing' | 'paused' | 'blocked' | undefined;
    let clip = '';

    function setControl(next: NonNullable<typeof control>) {
      control = next;
      const label =
        next === 'blocked'
          ? 'Play walkthrough'
          : next === 'paused'
            ? 'Resume walkthrough'
            : 'Pause walkthrough';
      pause.setAttribute('aria-label', label);
      pause.hidden = motion.matches;
    }

    function updatePlayback() {
      pause.hidden = motion.matches || !control;
      if (
        !inView ||
        document.hidden ||
        motion.matches ||
        control === 'paused' ||
        control === 'blocked'
      ) {
        video.pause();
        if (motion.matches) media.dataset.playing = 'false';
        return;
      }
      const dark = appearance === 'dark' || (appearance !== 'light' && theme.matches);
      const next = `${asset}${dark ? 'dark' : 'light'}-${narrow.matches ? 'phone' : 'desktop'}.mp4`;
      if (clip !== next) {
        clip = next;
        media.dataset.playing = 'false';
        video.src = clip;
      }
      if (!video.paused) return;
      void video.play().catch((error: DOMException) => {
        if (error.name === 'NotAllowedError' && clip === next && control !== 'paused')
          setControl('blocked');
      });
    }

    function onPlaying() {
      media.dataset.playing = String(!motion.matches);
      setControl('playing');
    }
    function togglePause() {
      setControl(control === 'playing' ? 'paused' : 'playing');
      updatePlayback();
    }

    video.addEventListener('playing', onPlaying);
    pause.addEventListener('click', togglePause);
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
      video.pause();
      video.removeEventListener('playing', onPlaying);
      pause.removeEventListener('click', togglePause);
      queries.forEach((query) => query.removeEventListener('change', updatePlayback));
      document.removeEventListener('visibilitychange', updatePlayback);
    };
  }, [asset]);

  return (
    <figure ref={frame} className="demo-media" aria-label={label}>
      <picture>
        <source
          data-dark-media={PHONE}
          media={`${PHONE} and ${DARK}`}
          srcSet={poster('dark-phone')}
        />
        <source media={PHONE} srcSet={poster('light-phone')} />
        <source data-dark-media="all" media={`all and ${DARK}`} srcSet={poster('dark-desktop')} />
        <img alt={posterAlt} src={poster('light-desktop')} />
      </picture>
      <video muted loop playsInline preload="none" aria-label={videoLabel} />
      <button className="demo-toggle" type="button" aria-label="Pause walkthrough" hidden />
    </figure>
  );
}

export function SearchFlowMotion() {
  useEffect(() => {
    const graph = document.querySelector('.landing .engine-flow');
    if (!graph) return;
    const observer = new IntersectionObserver(([entry]) =>
      graph.classList.toggle('in-view', entry.isIntersecting),
    );
    observer.observe(graph);
    return () => observer.disconnect();
  }, []);
  return null;
}
