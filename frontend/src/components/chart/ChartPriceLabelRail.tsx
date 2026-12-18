import { useEffect, useState } from 'react';
import { layoutPriceLevelTags, priceLabelColors, type PriceLevelTag } from '../../lib/price-label-layout';

export function ChartPriceLabelRail({ items, width, height, plotRight, light }: { items: PriceLevelTag[]; width: number; height: number; plotRight: number; light: boolean }) {
  const mobile = width < 520;
  const [openId, setOpenId] = useState<string | null>(null);
  const tags = layoutPriceLevelTags(items.map((item) => ({ ...item, height: mobile || !item.metric ? 22 : 36 })), 8, height - 32);
  const selected = mobile ? tags.find((tag) => tag.id === openId) : undefined;

  useEffect(() => {
    if (!openId) return;
    const dismiss = (event: PointerEvent) => {
      if (!(event.target instanceof Element) || !event.target.closest('[data-price-label]')) setOpenId(null);
    };
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpenId(null);
    };
    document.addEventListener('pointerdown', dismiss);
    document.addEventListener('keydown', keydown);
    return () => {
      document.removeEventListener('pointerdown', dismiss);
      document.removeEventListener('keydown', keydown);
    };
  }, [openId]);

  return <div className="pointer-events-none absolute inset-0 z-[6] overflow-hidden">
    <svg className="absolute inset-0 h-full w-full" aria-hidden="true">
      {tags.map((tag) => Math.abs(tag.displayY - tag.trueY) > 2 && <g key={tag.id} stroke={priceLabelColors[tag.tone][light ? 'light' : 'dark'][0]} fill="none"><path d={`M ${plotRight - 12} ${tag.displayY} H ${plotRight - 6} L ${plotRight - 2} ${tag.trueY}`} strokeWidth="1.2" /><circle cx={plotRight - 2} cy={tag.trueY} r="2" fill="currentColor" /></g>)}
    </svg>
    {tags.map((tag) => {
      const [accent, bg, border, text] = priceLabelColors[tag.tone][light ? 'light' : 'dark'];
      const metric = mobile ? tag.metric?.split(' · ')[0] : tag.metric;
      return <button type="button" key={tag.id} data-price-label title={mobile ? undefined : [tag.title, tag.metric].filter(Boolean).join(' · ')} aria-label={[tag.title, tag.metric].filter(Boolean).join(' · ')} aria-expanded={mobile ? openId === tag.id : undefined} onClick={mobile ? () => setOpenId((current) => current === tag.id ? null : tag.id) : undefined} className="pointer-events-auto absolute overflow-hidden rounded border px-2 py-0.5 text-left font-mono text-[10px] leading-[14px] tabular-nums" style={{ right: width - plotRight + 12, top: tag.displayY - tag.height / 2, height: tag.height, maxWidth: mobile ? 138 : 188, fontSize: mobile ? 9 : 10, paddingInline: mobile ? 4 : 8, background: bg, borderColor: border, borderLeft: `3px solid ${accent}`, color: text, whiteSpace: 'nowrap' }}>
        <span style={{ color: accent, fontWeight: 700 }}>{tag.title}</span>{metric && <span className={mobile ? ' ml-1' : ' block'}>{metric}</span>}
      </button>;
    })}
    {selected && <div data-price-label role="status" className="pointer-events-auto absolute z-10 rounded border border-border-base bg-surface-1 p-2 font-mono text-xs text-text-primary shadow-lg" style={{ right: width - plotRight + 12, top: Math.max(4, Math.min(height - 72, selected.displayY + 15)), maxWidth: Math.min(240, width - 24) }}>
      <div className="font-semibold">{selected.title}</div>
      {selected.metric && <div className="mt-1">{selected.metric}</div>}
    </div>}
  </div>;
}
