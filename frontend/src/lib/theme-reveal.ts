/**
 * Theme Circle Reveal (SenUI Free pattern).
 * Expands a circular clip-path from the theme toggle trigger over 650ms.
 * Falls back immediately to 0ms when prefers-reduced-motion is enabled or trigger is omitted.
 */
export function toggleThemeWithCircleReveal(
  triggerEl: HTMLElement | null | undefined,
  applyTheme: () => void,
): void {
  const prefersReduced =
    typeof window !== 'undefined' &&
    window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

  if (prefersReduced || !triggerEl || typeof document === 'undefined') {
    applyTheme();
    return;
  }

  const rect = triggerEl.getBoundingClientRect();
  const cx = rect.left + rect.width / 2;
  const cy = rect.top + rect.height / 2;
  const maxR = Math.hypot(
    Math.max(cx, window.innerWidth - cx),
    Math.max(cy, window.innerHeight - cy),
  );

  const keyframes: Keyframe[] = [
    { clipPath: `circle(0px at ${cx}px ${cy}px)` },
    { clipPath: `circle(${Math.ceil(maxR)}px at ${cx}px ${cy}px)` },
  ];
  const timing: KeyframeAnimationOptions = {
    duration: 650,
    easing: 'cubic-bezier(0.22, 1, 0.36, 1)',
  };

  const doc = document as Document & {
    startViewTransition?: (cb: () => void) => { ready: Promise<void> };
  };

  if (typeof doc.startViewTransition === 'function') {
    try {
      const transition = doc.startViewTransition(applyTheme);
      transition.ready
        .then(() => {
          document.documentElement.animate(keyframes, {
            ...timing,
            pseudoElement: '::view-transition-new(root)',
          });
        })
        .catch(() => {
          // Ignore transition abort on rapid toggles
        });
      return;
    } catch {
      // Fallback below
    }
  }

  applyTheme();
  if (typeof document.documentElement.animate === 'function') {
    document.documentElement.animate(keyframes, timing);
  }
}
