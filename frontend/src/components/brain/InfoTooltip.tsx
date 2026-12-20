import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import type { TooltipSpec } from '../../lib/brain-explain';

interface InfoTooltipProps {
  spec?: TooltipSpec | null;
  customContent?: ReactNode;
  popoverWidth?: number;
  popoverEstHeight?: number;
  children: ReactNode;
  className?: string;
  pinOnClick?: boolean;
  interactive?: boolean;
}

export function InfoTooltip({
  spec,
  customContent,
  popoverWidth = 320,
  popoverEstHeight = 148,
  children,
  className = '',
  pinOnClick = true,
  interactive = false,
}: InfoTooltipProps) {
  const triggerRef = useRef<HTMLDivElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [coords, setCoords] = useState<{ top: number; left: number; placeAbove: boolean }>({
    top: 0,
    left: 12,
    placeAbove: false,
  });

  const updatePosition = useCallback(() => {
    const el = triggerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const popWidth = Math.min(popoverWidth, window.innerWidth - 24);
    const left = Math.max(12, Math.min(window.innerWidth - popWidth - 12, rect.left));
    const spaceBelow = window.innerHeight - rect.bottom;
    const placeAbove = spaceBelow < popoverEstHeight && rect.top > popoverEstHeight;
    const top = placeAbove
      ? Math.max(12, rect.top - 8)
      : Math.min(window.innerHeight - 12, rect.bottom + 8);
    setCoords({ top, left, placeAbove });
  }, [popoverWidth, popoverEstHeight]);

  useEffect(() => {
    if (!open) return;
    updatePosition();
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
        setPinned(false);
      }
    };
    const handleOutside = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        triggerRef.current &&
        !triggerRef.current.contains(target) &&
        popoverRef.current &&
        !popoverRef.current.contains(target)
      ) {
        setOpen(false);
        setPinned(false);
      }
    };
    window.addEventListener('keydown', handleEsc);
    window.addEventListener('mousedown', handleOutside);
    window.addEventListener('scroll', updatePosition, true);
    window.addEventListener('resize', updatePosition);
    return () => {
      window.removeEventListener('keydown', handleEsc);
      window.removeEventListener('mousedown', handleOutside);
      window.removeEventListener('scroll', updatePosition, true);
      window.removeEventListener('resize', updatePosition);
    };
  }, [open, updatePosition]);

  if (!spec && !customContent) {
    return <div className={className}>{children}</div>;
  }

  return (
    <div
      ref={triggerRef}
      className={className}
      onMouseEnter={() => {
        if (!pinned) {
          updatePosition();
          setOpen(true);
        }
      }}
      onMouseLeave={() => {
        if (!pinned) setOpen(false);
      }}
      onFocus={() => {
        updatePosition();
        setOpen(true);
      }}
      onBlur={() => {
        if (!pinned) setOpen(false);
      }}
      onClick={(e) => {
        if (!pinOnClick) return;
        e.stopPropagation();
        updatePosition();
        setPinned((prev) => {
          const next = !prev;
          setOpen(next);
          return next;
        });
      }}
    >
      {children}
      {open && (
        <div
          ref={popoverRef}
          role={interactive ? 'dialog' : 'tooltip'}
          onClick={(e) => {
            if (interactive) e.stopPropagation();
          }}
          style={{
            top: coords.top,
            left: coords.left,
            width: popoverWidth,
            transform: coords.placeAbove ? 'translateY(-100%)' : 'none',
          }}
          className={`${interactive && pinned ? 'pointer-events-auto' : 'pointer-events-none'} fixed z-50 max-w-[calc(100vw-24px)]`}
        >
          <div
            style={{
              transformOrigin: coords.placeAbove ? 'bottom left' : 'top left',
            }}
            className="rounded-xl border border-border-active bg-surface-1 p-3 text-left text-xs shadow-[0_12px_28px_rgba(0,0,0,0.42)] animate-in fade-in-0 zoom-in-95 duration-100 ease-[cubic-bezier(0.23,1,0.32,1)] motion-reduce:animate-none"
          >
            {customContent ? (
              customContent
            ) : spec ? (
              <>
                <div className="font-semibold text-text-primary">{spec.title}</div>
                <p className="mt-1 leading-relaxed text-text-secondary">{spec.description}</p>
                {spec.benchmark && (
                  <div className="mt-2 border-t border-border-subtle pt-1.5 font-mono text-xs text-text-primary">
                    {spec.benchmark}
                  </div>
                )}
                {spec.rawCode && (
                  <div className="mt-1 font-mono text-xs text-text-muted">Mã: {spec.rawCode}</div>
                )}
              </>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}
