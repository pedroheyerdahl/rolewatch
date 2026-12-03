'use client';

import { useEffect } from 'react';

export function LandingPlayback() {
  useEffect(() => {
    const motion = matchMedia('(prefers-reduced-motion: reduce)');
    const theme = matchMedia('(prefers-color-scheme: dark)');
    const narrow = matchMedia('(max-width: 600px)');
    const cleanups: (() => void)[] = [];

    document.querySelectorAll<HTMLElement>('.landing [data-demo]').forEach((frame) => {
      const video = frame.querySelector('video')!;
      const pause = frame.querySelector<HTMLButtonElement>('.pause')!;
      const media = video.parentElement!;
      let inView = false;
      let paused = false;
      let clip = '';

      function updatePlayback() {
        const appearance = document.documentElement.dataset.appearance;
        const dark = appearance === 'dark' || (appearance !== 'light' && theme.matches);
        const prefix = frame.dataset.demo === 'management' ? 'management-' : '';
        const poster = (device: string) => `/landing/${prefix}${dark ? 'dark' : 'light'}-${device}${prefix ? '' : '-poster'}.webp`;
        const sources = frame.querySelectorAll<HTMLSourceElement>('picture source');
        sources[0].srcset = sources[1].srcset = poster('phone');
        sources[2].srcset = poster('desktop');
        frame.querySelector<HTMLImageElement>('picture img')!.src = poster('desktop');
        pause.hidden = motion.matches || !clip;
        if (!inView || document.hidden || motion.matches || paused) {
          video.pause();
          if (motion.matches) media.dataset.playing = 'false';
          return;
        }
        const next = `${dark ? 'dark' : 'light'}-${narrow.matches ? 'phone' : 'desktop'}`;
        if (clip !== next) {
          clip = next;
          media.dataset.playing = 'false';
          video.src = `/landing/${frame.dataset.demo === 'management' ? 'management-' : ''}${clip}.mp4`;
        }
        if (!video.paused) media.dataset.playing = 'true';
        void video.play().catch(() => {});
      }
      function onPlaying() {
        media.dataset.playing = String(!motion.matches);
        pause.hidden = motion.matches;
      }
      function togglePause() {
        paused = !paused;
        pause.dataset.paused = String(paused);
        const label = paused ? 'Resume walkthrough' : 'Pause walkthrough';
        pause.setAttribute('aria-label', label);
        pause.title = label;
        updatePlayback();
      }
      video.addEventListener('playing', onPlaying);
      pause.addEventListener('click', togglePause);
      [motion, theme, narrow].forEach((query) => query.addEventListener('change', updatePlayback));
      document.addEventListener('visibilitychange', updatePlayback);
      const observer = new IntersectionObserver(([entry]) => {
        inView = entry.intersectionRatio >= .35;
        updatePlayback();
      }, { threshold: .35 });
      observer.observe(media);
      const appearanceObserver = new MutationObserver(updatePlayback);
      appearanceObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-appearance'] });
      updatePlayback();
      cleanups.push(() => {
        observer.disconnect();
        appearanceObserver.disconnect();
        video.pause();
        video.removeEventListener('playing', onPlaying);
        pause.removeEventListener('click', togglePause);
        [motion, theme, narrow].forEach((query) => query.removeEventListener('change', updatePlayback));
        document.removeEventListener('visibilitychange', updatePlayback);
      });
    });
    const graph = document.querySelector('.landing .engine-flow');
    if (graph) {
      const observer = new IntersectionObserver(([entry]) => graph.classList.toggle('in-view', entry.isIntersecting));
      observer.observe(graph);
      cleanups.push(() => observer.disconnect());
    }
    return () => cleanups.forEach((cleanup) => cleanup());
  }, []);
  return null;
}
