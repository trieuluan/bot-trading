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
  const [edges, setEdges] = useState({ left: false, right: false });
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
    if (activeEl.offsetWidth === 0 || activeEl.offsetHeight === 0) return;

    setIndicator({
      left: activeEl.offsetLeft,
      top: activeEl.offsetTop,
      width: activeEl.offsetWidth,
      height: activeEl.offsetHeight,
      visible: true,
    });
  }, [value]);

  useLayoutEffect(() => {
    updateIndicator();
  }, [updateIndicator, items]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const onResize = () => {
      updateIndicator();
      setEdges({ left: container.scrollLeft > 2, right: container.scrollLeft + container.clientWidth < container.scrollWidth - 2 });
    };
    const observer = new ResizeObserver(onResize);
    observer.observe(container);
    Array.from(container.children).forEach((child) => observer.observe(child));
    container.addEventListener('scroll', onResize, { passive: true });
    onResize();
    return () => { observer.disconnect(); container.removeEventListener('scroll', onResize); };
  }, [updateIndicator, items]);

  return (
    <div className="min-w-0 max-w-full">
    <div className="relative min-w-0">
    <div
      ref={containerRef}
      role="tablist"
      aria-label={ariaLabel}
      onKeyDown={(e) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
        const idx = items.findIndex((i) => i.id === value);
        if (idx === -1) return;
        e.preventDefault();
        const nextIdx = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1 :
          e.key === 'ArrowRight' ? (idx + 1) % items.length : (idx - 1 + items.length) % items.length;
        const nextItem = items[nextIdx];
        onChange(nextItem.id);
        tabRefs.current[nextItem.id]?.focus();
      }}
      className={`relative flex max-w-full min-w-0 flex-nowrap items-center gap-1 overflow-x-auto overscroll-x-contain rounded-lg border border-border-base bg-surface-2 p-1 [scroll-padding-inline:16px] [touch-action:pan-x_pan-y] ${className}`}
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
            onFocus={(e) => e.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' })}
            className={`relative z-10 inline-flex min-h-[44px] max-w-full shrink-0 items-center gap-2 rounded-md px-2.5 py-1 text-xs font-semibold transition-colors duration-150 ${
              active ? 'text-text-primary' : 'text-text-secondary hover:text-text-primary'
            } ${tabClassName}`}
          >
            {item.label}
          </button>
        );
        return wrapTab ? <Fragment key={item.id}>{wrapTab(item, tabButton)}</Fragment> : tabButton;
      })}
    </div>
    {edges.left && <span aria-hidden="true" className="pointer-events-none absolute inset-y-1 left-1 z-20 w-5 rounded-l-md bg-gradient-to-r from-surface-2 to-transparent" />}
    {edges.right && <span aria-hidden="true" className="pointer-events-none absolute inset-y-1 right-1 z-20 w-5 rounded-r-md bg-gradient-to-l from-surface-2 to-transparent" />}
    </div>
    {(edges.left || edges.right) && <p className="mt-1 text-xs text-text-muted">← Vuốt ngang hoặc dùng phím mũi tên →</p>}
    </div>
  );
}
