"use client";

import { useEffect, useRef, useState } from "react";
import { COSTS, count, day as fmtDay, pct, signed, tone, usd } from "@/lib/format";

/** The width of an element, kept up to date, for charts drawn to fit it. */
export function useWidth(first = 600) {
  const box = useRef<HTMLDivElement>(null);
  const [w, set] = useState(first);
  useEffect(() => {
    const o = new ResizeObserver(([e]) => set(e.contentRect.width));
    o.observe(box.current!);
    return () => o.disconnect();
  }, []);
  return [box, w] as const;
}

/** Round grid lines around a range of values. */
export function scale(low: number, top: number) {
  const raw = (top - low || 1) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((k) => k * mag).find((s) => s >= raw)!;
  const hi = Math.ceil(top / step) * step, lo = Math.floor(low / step) * step;
  return { lo, hi, step, grid: Array.from({ length: Math.round((hi - lo) / step) + 1 }, (_, i) => lo + i * step) };
}

/** Profit by day: gains above the line, losses below it. */
export function DayBars({ days }: { days: { day: string; net: number; trades: number; cost?: number }[] }) {
  const [box, w] = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const H = 210, L = 64, T = 12, B = 26;
  const { lo, hi, step, grid } = scale(Math.min(...days.map((d) => d.net), 0), Math.max(...days.map((d) => d.net), 0));
  const Y = (v: number) => T + (1 - (v - lo) / (hi - lo || 1)) * (H - T - B);
  const slot = (w - L) / days.length, bw = Math.max(1, Math.min(24, slot - 2));
  const every = Math.max(1, Math.ceil(64 / slot));
  const d = at === null ? null : days[at];
  return (
    <div className="chart" ref={box} style={{ height: H }}>
      <svg width={w} height={H} role="img" aria-label="Profit after costs for each day" onPointerLeave={() => setAt(null)}
        onPointerMove={(e) => { const i = Math.floor((e.nativeEvent.offsetX - L) / slot); setAt(i >= 0 && i < days.length ? i : null); }}>
        {grid.map((v) => <g key={v}><line x1={L} x2={w} y1={Y(v)} y2={Y(v)} stroke={Math.abs(v) < step / 1e6 ? "var(--line-strong)" : "var(--line)"} />
          <text x={L - 8} y={Y(v) + 4} textAnchor="end" fontSize="12" fill="var(--ink-3)">{usd(v, step < 1 ? 2 : 0)}</text></g>)}
        {days.map((x, i) => {
          const y0 = Y(0), y1 = Y(x.net), up = x.net >= 0, r = Math.min(4, bw / 2, Math.abs(y1 - y0)), left = L + i * slot + (slot - bw) / 2;
          const s = up ? 1 : -1;
          return <path key={x.day} opacity={at === null || at === i ? 1 : 0.45} fill={up ? "var(--up-mark)" : "var(--down-mark)"}
            d={`M${left} ${y0}V${y1 + s * r}Q${left} ${y1} ${left + r} ${y1}H${left + bw - r}Q${left + bw} ${y1} ${left + bw} ${y1 + s * r}V${y0}Z`} />;
        })}
        {days.map((x, i) => i % every === 0 && <text key={x.day} x={L + i * slot + slot / 2} y={H - 6} textAnchor="middle" fontSize="12" fill="var(--ink-3)">{x.day.slice(8)}/{x.day.slice(5, 7)}</text>)}
      </svg>
      {d && at !== null && <div className="tip" style={{ left: Math.min(L + at * slot + slot, w - 170), top: 4 }}><b>{signed(d.net)}</b><br />{fmtDay(d.day)}<br />{count(d.trades, "trade")}{d.cost !== undefined && `, ${usd(d.cost)} in costs`}</div>}
    </div>
  );
}

/** Horizontal bars around zero. Used for profit by stock, setup and hour, and for cost per trade. */
export function HBars({ rows, format = signed, diverging = true }: { rows: { key: string; label: string; value: number; tip: string }[]; format?: (v: number) => string; diverging?: boolean }) {
  const hi = Math.max(...rows.map((r) => r.value), 0), lo = Math.min(...rows.map((r) => r.value), 0), all = hi - lo || 1;
  const zero = (-lo / all) * 100;
  return (
    <div className="hbars">{rows.map((r) => {
      const w = (Math.abs(r.value) / all) * 100, up = r.value >= 0;
      return (
        <div className="hbar" key={r.key} title={r.tip} tabIndex={0} aria-label={`${r.label}: ${format(r.value)}. ${r.tip}`}>
          <span className="hbar-l">{r.label}</span>
          <span className="track"><u style={{ left: `${zero}%` }} /><i style={{ left: `${up ? zero : zero - w}%`, width: `${w}%`, background: up ? "var(--up-mark)" : "var(--down-mark)", borderRadius: up ? "0 4px 4px 0" : "4px 0 0 4px" }} /></span>
          <span className={`n ${diverging ? tone(r.value) : ""}`}>{format(r.value)}</span>
        </div>
      );
    })}</div>
  );
}

const COST_COLOR: Record<string, string> = { spread: "var(--c1)", slippage: "var(--c2)", commission: "var(--c3)", clearing: "var(--c4)", regulatory: "var(--c5)" };

/** Where the costs went, as one bar and the table behind it. */
export function CostSplit({ costs, labels }: { costs: Partial<Record<string, number>>; labels?: boolean }) {
  const rows = Object.keys(COSTS).map((k) => ({ k, v: costs[k] ?? 0 }));
  const total = rows.reduce((s, r) => s + r.v, 0);
  return (
    <div className="stack">
      {total > 0 && <div className="seg-bar" aria-hidden>{rows.filter((r) => r.v > 0).map((r) => <i key={r.k} title={`${COSTS[r.k]}: ${usd(r.v)}`} style={{ flexGrow: r.v / total, flexBasis: 0, background: COST_COLOR[r.k] }} />)}</div>}
      <table><thead><tr><th>Cost</th>{labels && <th>Certainty</th>}<th className="n">Share</th><th className="n">Amount</th></tr></thead>
        <tbody>{rows.map((r) => <tr key={r.k}><td><span className="row"><span className="dot" style={{ background: COST_COLOR[r.k] }} />{COSTS[r.k]}</span></td>
          {labels && <td><span className="tag">{r.k === "spread" || r.k === "slippage" ? "Estimated" : "Known"}</span></td>}
          <td className="n">{total ? pct((r.v / total) * 100, 0) : "–"}</td><td className="n">{usd(r.v)}</td></tr>)}
          <tr><td className="strong">Total</td>{labels && <td />}<td /><td className="n strong">{usd(total)}</td></tr></tbody></table>
    </div>
  );
}
