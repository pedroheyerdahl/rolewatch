'use client';

import {
  getShaderColorFromString,
  getShaderNoiseTexture,
  ShaderMount,
} from '@paper-design/shaders';
import { useEffect, useRef, useState } from 'react';
import { interactiveDotOrbit } from './interactive-dot-orbit';

const offscreen = [-1, -1];
const orbitColors = {
  light: ['#2f785ea0', '#307c90a0', '#7464a78f'],
  dark: ['#74bea7b0', '#93b4cea0', '#b0a6d690'],
};
const hoverColors = {
  light: ['#7950bc', '#197f98', '#278352'],
  dark: ['#aa87f4', '#50c4c8', '#7af5b3'],
};

export default function LandingDotOrbit({ labels }: { labels: { pause: string; resume: string } }) {
  const artworkRef = useRef<HTMLDivElement>(null);
  const pauseRef = useRef<HTMLButtonElement>(null);
  const [showControl, setShowControl] = useState(false);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    const mountPoint = artworkRef.current;
    const hero = mountPoint?.parentElement;
    const button = pauseRef.current;
    const noise = getShaderNoiseTexture();
    if (!mountPoint || !hero || !button || !noise) return;
    const artwork = mountPoint;

    const desktop = matchMedia('(min-width: 601px)');
    const systemAppearance = matchMedia('(prefers-color-scheme: dark)');
    const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
    let shader: ShaderMount | undefined;
    let ready = false;
    let mounted = true;
    let unavailable = false;
    let userPaused = false;
    let pointer = offscreen;
    let pointerFrame = 0;

    function clearPointer() {
      cancelAnimationFrame(pointerFrame);
      pointerFrame = 0;
      pointer = offscreen;
      shader?.setUniforms({ u_pointer: offscreen });
    }

    function syncPlayback() {
      const animate = !userPaused && !reducedMotion.matches;
      if (!animate) clearPointer();
      shader?.setSpeed(animate ? 1.15 : 0);
    }

    function update() {
      if (!desktop.matches) {
        clearPointer();
        shader?.dispose();
        shader = undefined;
        setShowControl(false);
        return;
      }
      if (!ready || unavailable) return;

      const override = document.documentElement.dataset.appearance;
      const dark = override === 'dark' || (override !== 'light' && systemAppearance.matches);
      const palette = {
        u_colors: orbitColors[dark ? 'dark' : 'light'].map(getShaderColorFromString),
        u_hoverColors: hoverColors[dark ? 'dark' : 'light'].map(getShaderColorFromString),
      };
      if (shader) {
        shader.setUniforms(palette);
      } else {
        try {
          shader = new ShaderMount(
            artwork,
            interactiveDotOrbit,
            {
              ...palette,
              u_pointer: offscreen,
              u_noiseTexture: noise,
              u_colorBack: [0, 0, 0, 0],
              u_colorsCount: 3,
              u_stepsPerColor: 4,
              u_size: 0.24,
              u_sizeRange: 0.14,
              u_spreading: 0.8,
              u_fit: 0,
              u_scale: 0.63,
              u_rotation: 0,
              u_offsetX: 0,
              u_offsetY: 0,
              u_originX: 0.5,
              u_originY: 0.5,
              u_worldWidth: 0,
              u_worldHeight: 0,
            },
            undefined,
            0,
            2800,
            1,
            600_000,
          );
        } catch {
          // Construction can fail on browsers without WebGL2.
          artwork.replaceChildren();
          unavailable = true;
          return;
        }
      }
      syncPlayback();
      setShowControl(!reducedMotion.matches);
    }

    function followPointer(event: PointerEvent) {
      if (!shader || userPaused || reducedMotion.matches || event.pointerType !== 'mouse') return;
      const rect = artwork.getBoundingClientRect();
      pointer = [
        (event.clientX - rect.left) / rect.width,
        1 - (event.clientY - rect.top) / rect.height,
      ];
      if (!pointerFrame) {
        pointerFrame = requestAnimationFrame(() => {
          pointerFrame = 0;
          shader?.setUniforms({ u_pointer: pointer });
        });
      }
    }

    function togglePlayback() {
      userPaused = !userPaused;
      setPaused(userPaused);
      syncPlayback();
    }

    const preferences = [desktop, systemAppearance, reducedMotion];
    preferences.forEach((query) => query.addEventListener('change', update));
    hero.addEventListener('pointermove', followPointer, { passive: true });
    hero.addEventListener('pointerleave', clearPointer);
    window.addEventListener('blur', clearPointer);
    button.addEventListener('click', togglePlayback);
    void noise
      .decode()
      .then(() => {
        if (!mounted) return;
        ready = true;
        update();
      })
      .catch(() => {});

    return () => {
      mounted = false;
      cancelAnimationFrame(pointerFrame);
      shader?.dispose();
      preferences.forEach((query) => query.removeEventListener('change', update));
      hero.removeEventListener('pointermove', followPointer);
      hero.removeEventListener('pointerleave', clearPointer);
      window.removeEventListener('blur', clearPointer);
      button.removeEventListener('click', togglePlayback);
    };
  }, []);

  const label = paused ? labels.resume : labels.pause;
  return (
    <>
      <div className="landing-dot-orbit" ref={artworkRef} aria-hidden="true" />
      <button
        className="pause orbit-pause"
        type="button"
        ref={pauseRef}
        hidden={!showControl}
        data-paused={paused}
        aria-label={label}
        title={label}
      />
    </>
  );
}
