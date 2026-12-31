"use client";

import { useState } from "react";
import { il, ny, price, signedPct } from "@/lib/format";
import type { ChartOf } from "@/lib/plays";
import { arrows, scale, useSize } from "./charts";

const R = 58, T = 12, B = 40, MINUTES = 390;
const HOURS = [0, 90, 180, 270, 360]; // 09:30, 11:00, 12:30, 14:00, 15:30

/** The chart of today with what was read from it: the balance point, the turning points, support, resistance and the trades. */
export function DayChart({ c }: { c: ChartOf }) {
  const [box, w, H] = useSize(340);
  const [at, setAt] = useState<number | null>(null);
  const n = c.price.length - 1;
  const shown = [...c.price, ...c.balance, ...c.turns.map((t) => t.price), ...c.trades.flatMap((t) => [t.entry, t.exit ?? t.entry])];
  let low = Math.min(...shown), high = Math.max(...shown);
  const near = (v: number | null): v is number => v !== null && v > low - (high - low) * 0.5 && v < high + (high - low) * 0.5; // a level far away would press the line flat
  const levels = ([["Resistance", c.above], ["Support", c.below]] as const).filter((x): x is ["Resistance" | "Support", number] => near(x[1]));
  low = Math.min(low, ...levels.map((l) => l[1])); high = Math.max(high, ...levels.map((l) => l[1]));
  const { lo, hi, grid } = scale(low, high);
  const X = (m: number) => 4 + (m / MINUTES) * (w - R - 8);
  const Y = (v: number) => T + (1 - (v - lo) / (hi - lo || 1)) * (H - T - B);
  const line = (vs: number[]) => vs.map((v, i) => `${i ? "L" : "M"}${X(i + 1).toFixed(1)} ${Y(v).toFixed(1)}`).join("");
  const minute = (ts: number) => (ts - c.open_ts) / 60;
  const i = at === null ? null : Math.min(at, n);
  const hit = i === null ? null : c.trades.flatMap((t) => [{ m: minute(t.enter), text: `${t.side > 0 ? "Bought" : "Sold short"} at ${price(t.entry)}: ${t.why}` }, ...(t.leave && t.exit !== null ? [{ m: minute(t.leave), text: `Closed at ${price(t.exit)}, ${signedPct((t.exit / t.entry - 1) * 100 * t.side)}` }] : [])]).map((x) => ({ ...x, d: Math.abs(x.m - i - 1) })).filter((x) => x.d < 5).sort((a, b) => a.d - b.d)[0];
  const turn = i === null ? null : c.turns.find((t) => Math.abs(t.minute - i) < 4);
  const last = c.price[n], k = c.trades.length > 6 ? 0.6 : 1; // many trades of a few minutes each need smaller marks
  return (
    <>
      <div className="chart" style={{ height: 340 }} ref={box}>
        <svg width={w} height={H} role="img" tabIndex={0} aria-label={`${c.market} today: ${price(last)}, balance point ${price(c.balance[n])}, ${c.turns.length} turning points`} onPointerLeave={() => setAt(null)} onBlur={() => setAt(null)} onKeyDown={arrows(at, n, setAt, 5)}
          onPointerMove={(e) => setAt(Math.max(0, Math.min(n, Math.round(((e.nativeEvent.offsetX - 4) / (w - R - 8)) * MINUTES) - 1)))}>
          {grid.map((v) => <g key={v}><line x1={0} x2={w - R} y1={Y(v)} y2={Y(v)} stroke="var(--line)" />{Math.abs(Y(v) - Y(last)) > 14 && <text x={w - R + 8} y={Y(v) + 4} fontSize="12" fill="var(--ink-3)">{price(v)}</text>}</g>)}
          {HOURS.map((m) => { const ts = c.open_ts + m * 60; return X(m) < w - R - 14 && <g key={m} fontSize="12" textAnchor={m ? "middle" : "start"}><text x={X(m)} y={H - 22} fill="var(--ink-2)">{ny(ts, false)}</text><text x={X(m)} y={H - 6} fill="var(--ink-3)">{il(ts)}</text></g>; })}
          {levels.map(([name, v]) => <g key={name}><line x1={0} x2={w - R} y1={Y(v)} y2={Y(v)} stroke="var(--ink-2)" strokeDasharray="6 4" /><text x={w - R - 6} y={Y(v) + (name === "Resistance" ? -6 : 15)} textAnchor="end" fontSize="12" fill="var(--ink-2)" stroke="var(--surface)" strokeWidth="4" paintOrder="stroke">{name} {price(v)}</text></g>)}
          <path d={line(c.balance)} fill="none" stroke="var(--ink-3)" strokeWidth="1.5" strokeDasharray="2 4" strokeLinecap="round" />
          <path d={line(c.price)} fill="none" stroke="var(--series)" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
          {c.turns.map((t) => <circle key={`${t.minute}-${t.side}`} cx={X(t.minute + 1)} cy={Y(t.price)} r="4.5" fill="var(--surface)" stroke="var(--ink)" strokeWidth="1.75" />)}
          {c.trades.map((t) => <g key={t.enter} stroke="var(--surface)" strokeWidth={4 * k} paintOrder="stroke">
            <path d={triangle(X(minute(t.enter)), Y(t.entry), t.side, k)} fill="var(--ink)" />
            {t.leave && t.exit !== null && <><circle cx={X(minute(t.leave))} cy={Y(t.exit)} r={6 * k} fill={(t.exit - t.entry) * t.side > 0 ? "var(--good-mark)" : "var(--bad-mark)"} /><path d={sign(X(minute(t.leave)), Y(t.exit), (t.exit - t.entry) * t.side > 0, k)} stroke="#fff" strokeWidth={1.5 * k} /></>}</g>)}
          {i === null && <circle cx={X(n + 1)} cy={Y(last)} r="4.5" fill="var(--series)" stroke="var(--surface)" strokeWidth="2" />}
          <text x={w - R + 8} y={Y(last) + 4} fontSize="12" fontWeight="600" fill="var(--ink)">{price(last)}</text>
          {i !== null && <><line x1={X(i + 1)} x2={X(i + 1)} y1={T} y2={H - B} stroke="var(--line-strong)" /><circle cx={X(i + 1)} cy={Y(c.price[i])} r="4.5" fill="var(--series)" stroke="var(--surface)" strokeWidth="2" /></>}
        </svg>
        {i !== null && <div className="tip" style={{ top: 4, whiteSpace: "normal", maxWidth: 250, ...(X(i) > w / 2 ? { right: w - X(i) + 12 } : { left: X(i) + 12 }) }}><b>{price(c.price[i])}</b><br />Balance point {price(c.balance[i])}<br />{ny(c.open_ts + (i + 1) * 60, false)} New York, {il(c.open_ts + (i + 1) * 60)} Israel{turn && <><br />Turning point: a {turn.side > 0 ? "high" : "low"} at {price(turn.price)}</>}{hit && <><br />{hit.text}</>}</div>}
      </div>
      <div className="legend">
        <span><svg width="18" height="4" aria-hidden><path d="M1 2h16" stroke="var(--series)" strokeWidth="2.5" strokeLinecap="round" /></svg>Price</span>
        <span><svg width="18" height="4" aria-hidden><path d="M1 2h16" stroke="var(--ink-3)" strokeWidth="2" strokeDasharray="1 4" strokeLinecap="round" /></svg>Balance point</span>
        <span><svg width="12" height="12" aria-hidden><circle cx="6" cy="6" r="4.5" fill="none" stroke="var(--ink)" strokeWidth="1.75" /></svg>Turning point</span>
        <span><svg width="18" height="4" aria-hidden><path d="M1 2h16" stroke="var(--ink-2)" strokeWidth="1.5" strokeDasharray="5 3" /></svg>Support or resistance</span>
        {c.trades.length > 0 && <><span><svg width="12" height="12" aria-hidden><path d="M6 1l5 9H1z" fill="var(--ink)" /></svg>Trade opened</span>
          <span><svg width="12" height="12" aria-hidden><circle cx="6" cy="6" r="5.5" fill="var(--good-mark)" /><path d="M3.5 6h5M6 3.5v5" stroke="#fff" strokeWidth="1.4" /></svg>Closed with a gain</span>
          <span><svg width="12" height="12" aria-hidden><circle cx="6" cy="6" r="5.5" fill="var(--bad-mark)" /><path d="M3.5 6h5" stroke="#fff" strokeWidth="1.4" /></svg>With a loss</span></>}
      </div>
    </>
  );
}

const triangle = (x: number, y: number, side: number, k: number) => `M${x} ${y - side * 7 * k}L${x + 7 * k} ${y + side * 5.5 * k}H${x - 7 * k}Z`;
const sign = (x: number, y: number, gain: boolean, k: number) => `M${x - 3 * k} ${y}H${x + 3 * k}${gain ? `M${x} ${y - 3 * k}V${y + 3 * k}` : ""}`;
