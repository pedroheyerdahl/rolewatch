'use client';

import { DotOrbit } from '@paper-design/shaders-react';
import { useEffect, useState } from 'react';

const sizing = { width: '100%', height: '100%', minPixelRatio: 1, maxPixelCount: 600_000 };
const orbitColors = {
  light: ['#2f785ea0', '#307c90a0', '#7464a78f'],
  dark: ['#74bea7b0', '#93b4cea0', '#b0a6d690'],
};

export default function LandingDotOrbit() {
  const [appearance, setAppearance] = useState<'light' | 'dark' | null>(null);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    const desktop = matchMedia('(min-width: 601px)');
    const systemAppearance = matchMedia('(prefers-color-scheme: dark)');
    const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
    let supportsWebGL: boolean | undefined;
    let played = false;
    let timer: number | undefined;

    function stop() {
      clearTimeout(timer);
      setPlaying(false);
    }

    function update() {
      if (!desktop.matches) {
        setAppearance(null);
        stop();
        return;
      }
      if (supportsWebGL === undefined) {
        // Paper's React mount needs a WebGL2 context. Keep the CSS background when none is available.
        const context = document.createElement('canvas').getContext('webgl2');
        supportsWebGL = Boolean(context);
        context?.getExtension('WEBGL_lose_context')?.loseContext();
      }
      if (!supportsWebGL) return;

      const override = document.documentElement.dataset.appearance;
      setAppearance(override === 'dark' || override === 'light' ? override : systemAppearance.matches ? 'dark' : 'light');
      if (reducedMotion.matches || document.hidden) {
        stop();
      } else if (!played) {
        played = true;
        setPlaying(true);
        timer = window.setTimeout(stop, 4400);
      }
    }

    const preferences = [desktop, systemAppearance, reducedMotion];
    preferences.forEach(query => query.addEventListener('change', update));
    document.addEventListener('visibilitychange', update);
    update();

    return () => {
      clearTimeout(timer);
      preferences.forEach(query => query.removeEventListener('change', update));
      document.removeEventListener('visibilitychange', update);
    };
  }, []);

  return <div className="landing-dot-orbit" aria-hidden="true">
    {appearance && <DotOrbit {...sizing} colors={orbitColors[appearance]} colorBack="#00000000"
      frame={2800} speed={playing ? 0.72 : 0} scale={0.63} size={0.24} sizeRange={0.14} spreading={0.42} />}
  </div>;
}
