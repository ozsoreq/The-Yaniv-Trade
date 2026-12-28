"use client";

import { useState } from "react";
import type { Point } from "@/lib/analytics";
import { ny, nyDay, signed, usd } from "@/lib/format";
import { scale, useWidth } from "./charts";

const H = 240, L = 62, R = 12, T = 12, B = 26;
const short = (ts: number) => { const d = nyDay(ts); return `${d.slice(8)}/${d.slice(5, 7)}`; };

/** Profit so far after every trade, before and after costs, or how far it stood below its highest point.
    One day runs along the clock. Several days give each trade the same room, because nights would leave gaps. */
export function ProfitCurve({ points, look, oneDay }: { points: Point[]; look: "profit" | "drop"; oneDay: boolean }) {
  const [box, w] = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const drop = look === "drop";
  const main = points.map((p) => (drop ? p.drop : p.net)), other = drop ? [] : points.map((p) => p.gross);
  const { lo, hi, step, grid } = scale(Math.min(0, ...main, ...other), Math.max(0, ...main, ...other));
  const t0 = points[0].ts, span = Math.max(1, points[points.length - 1].ts - t0), n = points.length - 1;
  const X = (i: number) => L + (oneDay ? (points[i].ts - t0) / span : i / n) * (w - L - R);
  const Y = (v: number) => T + (1 - (v - lo) / (hi - lo || 1)) * (H - T - B);
  const line = (vs: number[]) => vs.map((v, i) => (i === 0 ? `M${X(0).toFixed(1)} ${Y(v).toFixed(1)}` : oneDay ? `H${X(i).toFixed(1)}V${Y(v).toFixed(1)}` : `L${X(i).toFixed(1)} ${Y(v).toFixed(1)}`)).join("");
  const color = drop ? "var(--down-mark)" : "var(--series)";
  const want = Math.max(2, Math.floor((w - L) / 110));
  const every = oneDay ? [300, 600, 900, 1800, 3600, 7200].find((s) => span / s <= want) ?? 7200 : 0;
  const marks = oneDay
    ? Array.from({ length: Math.floor((t0 + span) / every) - Math.ceil(t0 / every) + 1 }, (_, i) => (Math.ceil(t0 / every) + i) * every).map((t) => ({ x: L + ((t - t0) / span) * (w - L - R), text: ny(t, false) }))
    : points.flatMap((p, i) => (i > 0 && (i === 1 || short(p.ts) !== short(points[i - 1].ts)) ? [{ x: X(i), text: short(p.ts) }] : []));
  const spaced = marks.reduce<typeof marks>((out, m) => (m.x > L + 14 && m.x < w - 20 && (!out.length || m.x - out[out.length - 1].x > 54) ? [...out, m] : out), []);
  const p = at === null ? null : points[Math.min(at, n)];
  const pick = (x: number) => { let best = 0; for (let i = 1; i <= n; i++) if (Math.abs(X(i) - x) < Math.abs(X(best) - x)) best = i; setAt(best); };
  const i = Math.min(at ?? 0, n);
  return (
    <div className="stack tight">
      <div className="chart" ref={box} style={{ height: H }}>
        <svg width={w} height={H} role="img" tabIndex={0} aria-label={drop ? `Drop from the highest point, now ${usd(Math.abs(main[n]))}` : `Profit after costs over ${n} trades, now ${signed(main[n])}`}
          onPointerLeave={() => setAt(null)} onPointerMove={(e) => pick(e.nativeEvent.offsetX)} onBlur={() => setAt(null)}
          onKeyDown={(e) => { const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0; if (d) { e.preventDefault(); setAt(Math.max(0, Math.min(n, (at ?? (d > 0 ? -1 : n + 1)) + d))); } }}>
          <defs><linearGradient id={`fade-${look}`} x1="0" x2="0" y1={drop ? 1 : 0} y2={drop ? 0 : 1}><stop offset="0" stopColor={color} stopOpacity=".22" /><stop offset="1" stopColor={color} stopOpacity=".02" /></linearGradient></defs>
          {grid.map((v) => <g key={v}><line x1={L} x2={w} y1={Y(v)} y2={Y(v)} stroke={Math.abs(v) < step / 1e6 ? "var(--line-strong)" : "var(--line)"} /><text x={L - 8} y={Y(v) + 4} textAnchor="end" fontSize="12" fill="var(--ink-3)">{usd(v, step < 1 ? 2 : 0)}</text></g>)}
          {spaced.map((m) => <text key={m.x} x={m.x} y={H - 6} textAnchor="middle" fontSize="12" fill="var(--ink-3)">{m.text}</text>)}
          <path d={`${line(main)}V${Y(0)}H${X(0)}Z`} fill={`url(#fade-${look})`} />
          {!drop && <path d={line(other)} fill="none" stroke="var(--ink-3)" strokeWidth="1.5" strokeDasharray="4 4" strokeLinejoin="round" />}
          <path d={line(main)} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
          {at === null && <circle cx={X(n)} cy={Y(main[n])} r="4.5" fill={color} stroke="var(--surface)" strokeWidth="2" />}
          {p && <><line x1={X(i)} x2={X(i)} y1={T} y2={H - B} stroke="var(--line-strong)" />{!drop && <circle cx={X(i)} cy={Y(other[i])} r="3.5" fill="var(--ink-3)" stroke="var(--surface)" strokeWidth="2" />}<circle cx={X(i)} cy={Y(main[i])} r="4.5" fill={color} stroke="var(--surface)" strokeWidth="2" /></>}
        </svg>
        {p && <div className="tip" style={{ top: 4, ...(X(i) > w / 2 ? { right: w - X(i) + 12 } : { left: X(i) + 12 }) }}>
          <b>{drop ? `${usd(Math.abs(p.drop))} below the peak` : `${signed(p.net)} after costs`}</b>{!drop && <><br />{signed(p.gross)} before costs</>}
          <br />{p.trade ? `${p.trade.symbol} closed ${signed(p.trade.net)}` : "Start"}<br />{!oneDay && `${short(p.ts)}, `}{ny(p.ts)} New York</div>}
      </div>
      {!drop && <div className="legend"><span><svg width="18" height="4" aria-hidden><path d="M1 2h16" stroke="var(--series)" strokeWidth="2.5" strokeLinecap="round" /></svg>After costs</span><span><svg width="18" height="4" aria-hidden><path d="M1 2h16" stroke="var(--ink-3)" strokeWidth="2" strokeDasharray="4 3" /></svg>Before costs</span>{!oneDay && <span>Each trade takes the same width</span>}</div>}
    </div>
  );
}
