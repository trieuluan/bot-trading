import {
  Fragment,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';

export interface StretchyTabItem<T extends string> {
  id: T;
  label: ReactNode;
}

interface StretchyTabsProps<T extends string> {
  items: StretchyTabItem<T>[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  className?: string;
  tabClassName?: string;
  wrapTab?: (item: StretchyTabItem<T>, tabButton: ReactNode) => ReactNode;
}

/**
 * SenUI Free: Stretchy Tabs (https://senui.app/components/animated-tabs)
 * Accessible tablist with a sliding pill indicator (180ms ease-out) and ArrowLeft/ArrowRight navigation.
 */
export function StretchyTabs<T extends string>({
  items,
  value,
  onChange,
  ariaLabel,
  className = '',
  tabClassName = '',
  wrapTab,
}: StretchyTabsProps<T>) {
  const containerRef = useRef<HTMLDivElement>(null);
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [indicator, setIndicator] = useState<{
    left: number;
    top: number;
    width: number;
    height: number;
    visible: boolean;
  }>({ left: 0, top: 0, width: 0, height: 0, visible: false });

  const updateIndicator = useCallback(() => {
    const container = containerRef.current;
    const activeEl = tabRefs.current[value];
    if (!container || !activeEl) {
      setIndicator((prev) => (prev.visible ? { ...prev, visible: false } : prev));
      return;
    }
    const cRect = container.getBoundingClientRect();
    const bRect = activeEl.getBoundingClientRect();
    if (bRect.width === 0 || bRect.height === 0) return;

    setIndicator({
      left: bRect.left - cRect.left,
      top: bRect.top - cRect.top,
      width: bRect.width,
      height: bRect.height,
      visible: true,
    });
  }, [value]);

  useLayoutEffect(() => {
    updateIndicator();
  }, [updateIndicator, items]);

  useEffect(() => {
    const onResize = () => updateIndicator();
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [updateIndicator]);

  return (
    <div
      ref={containerRef}
      role="tablist"
      aria-label={ariaLabel}
      onKeyDown={(e) => {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        const idx = items.findIndex((i) => i.id === value);
        if (idx === -1) return;
        e.preventDefault();
        const nextIdx =
          e.key === 'ArrowRight'
            ? (idx + 1) % items.length
            : (idx - 1 + items.length) % items.length;
        const nextItem = items[nextIdx];
        onChange(nextItem.id);
        tabRefs.current[nextItem.id]?.focus();
      }}
      className={`relative inline-flex max-w-full flex-wrap items-center gap-1 rounded-lg border border-border-base bg-surface-2 p-1 ${className}`}
    >
      <span
        aria-hidden="true"
        className="pointer-events-none absolute top-0 left-0 rounded-md border border-border-active bg-surface-3 transition-[transform,width,height,opacity] duration-[180ms] ease-[cubic-bezier(0.23,1,0.32,1)]"
        style={{
          width: indicator.width,
          height: indicator.height,
          transform: `translate3d(${indicator.left}px, ${indicator.top}px, 0)`,
          opacity: indicator.visible ? 1 : 0,
        }}
      />
      {items.map((item) => {
        const active = item.id === value;
        const tabButton = (
          <button
            key={item.id}
            ref={(el) => {
              tabRefs.current[item.id] = el;
            }}
            type="button"
            role="tab"
            aria-selected={active}
            tabIndex={active ? 0 : -1}
            onClick={() => onChange(item.id)}
            className={`relative z-10 inline-flex min-h-[32px] items-center gap-2 rounded-md px-2.5 py-1 text-xs font-semibold transition-colors duration-150 ${
              active ? 'text-text-primary' : 'text-text-secondary hover:text-text-primary'
            } ${tabClassName}`}
          >
            {item.label}
          </button>
        );
        return wrapTab ? <Fragment key={item.id}>{wrapTab(item, tabButton)}</Fragment> : tabButton;
      })}
    </div>
  );
}
