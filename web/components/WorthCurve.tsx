"use client";

import { useState } from "react";
import { axisUsd, cents, day, dayMonth, pct, usd } from "@/lib/format";
import { arrows, scale, useSize } from "./charts";

export type WorthPoint = { date: string; worth: number; fund?: number };
const L = 68, R = 12, T = 12, B = 26;

/** What the money was worth at the end of every day beside an index fund, or how far it stood below its highest point. */
export function WorthCurve({ points, start, look }: { points: WorthPoint[]; start: number; look: "worth" | "drop" }) {
  const [box, w, H] = useSize(280);
  const [at, setAt] = useState<number | null>(null);
  const drop = look === "drop";
  let top = start;
  const all = [{ date: "", worth: start, fund: points[0]?.fund }, ...points].map((p) => { top = Math.max(top, p.worth); return { ...p, drop: (p.worth / top - 1) * 100 }; });
  const n = all.length - 1;
  const main = all.map((p) => (drop ? p.drop : p.worth)), fund = drop ? [] : all.map((p) => p.fund);
  const known = fund.filter((v): v is number => v !== undefined);
  const { lo, hi, step, grid } = drop ? scale(Math.min(-0.1, ...main), 0) : scale(Math.min(...main, ...known), Math.max(...main, ...known));
  const X = (i: number) => L + (i / Math.max(1, n)) * (w - L - R);
  const Y = (v: number) => T + (1 - (v - lo) / (hi - lo || 1)) * (H - T - B);
  const line = (vs: (number | undefined)[]) => vs.reduce<string>((d, v, i) => (v === undefined ? d : `${d}${d ? "L" : "M"}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`), "");
  const color = drop ? "var(--down-mark)" : "var(--series)";
  const years = n > 300;
  const marks = all.flatMap((p, i) => {
    if (i < 1) return [];
    const text = years ? p.date.slice(0, 4) : dayMonth(p.date);
    return i === 1 || (years ? all[i - 1].date.slice(0, 4) !== text : true) ? [{ x: X(i), text }] : [];
  }).reduce<{ x: number; text: string }[]>((out, m) => (m.x > L + 16 && m.x < w - 22 && (!out.length || m.x - out[out.length - 1].x > 62) ? [...out, m] : out), []);
  const label = (v: number) => (drop ? pct(v, step < 1 ? 1 : 0) : axisUsd(v, step));
  const i = Math.min(at ?? 0, n), p = at === null ? null : all[i];
  return (
    <>
      <div className="chart fill" ref={box}>
        <svg width={w} height={H} role="img" tabIndex={0} aria-label={drop ? `Distance from the highest point, now ${pct(main[n])}` : `Value of the money over ${n} days, from ${usd(start, 0)} to ${usd(main[n], 0)}`}
          onPointerLeave={() => setAt(null)} onPointerMove={(e) => setAt(Math.max(0, Math.min(n, Math.round(((e.nativeEvent.offsetX - L) / (w - L - R)) * n))))} onBlur={() => setAt(null)} onKeyDown={arrows(at, n, setAt, Math.max(1, Math.round(n / 100)))}>
          {grid.map((v) => <g key={v}><line x1={L} x2={w} y1={Y(v)} y2={Y(v)} stroke="var(--line)" /><text x={L - 8} y={Y(v) + 4} textAnchor="end" fontSize="12" fill="var(--ink-3)">{label(v)}</text></g>)}
          <line x1={L} x2={w} y1={Y(drop ? 0 : start)} y2={Y(drop ? 0 : start)} stroke="var(--line-strong)" />
          {marks.map((m) => <text key={m.x} x={m.x} y={H - 6} textAnchor="middle" fontSize="12" fill="var(--ink-3)">{m.text}</text>)}
          {drop && <path d={`${line(main)}V${Y(0)}H${X(0)}Z`} fill={color} opacity=".12" />}
          {known.length > 0 && <path d={line(fund)} fill="none" stroke="var(--ink-3)" strokeWidth="1.5" strokeDasharray="4 4" strokeLinejoin="round" />}
          <path d={line(main)} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
          {at === null && <circle cx={X(n)} cy={Y(main[n])} r="4.5" fill={color} stroke="var(--surface)" strokeWidth="2" />}
          {p && <><line x1={X(i)} x2={X(i)} y1={T} y2={H - B} stroke="var(--line-strong)" />{!drop && p.fund !== undefined && <circle cx={X(i)} cy={Y(p.fund)} r="3.5" fill="var(--ink-3)" stroke="var(--surface)" strokeWidth="2" />}<circle cx={X(i)} cy={Y(main[i])} r="4.5" fill={color} stroke="var(--surface)" strokeWidth="2" /></>}
        </svg>
        {p && <div className="tip" style={{ top: 4, ...(X(i) > w / 2 ? { right: w - X(i) + 12 } : { left: X(i) + 12 }) }}><b>{usd(p.worth, cents(p.worth))}</b>{drop ? <><br />{pct(Math.abs(p.drop))} below the highest point</> : p.fund !== undefined && <><br />{usd(p.fund, cents(p.fund))} in the index fund</>}<br />{p.date ? day(p.date) : "Start"}</div>}
      </div>
      {!drop && known.length > 0 && <div className="legend"><span><svg width="18" height="4" aria-hidden><path d="M1 2h16" stroke="var(--series)" strokeWidth="2.5" strokeLinecap="round" /></svg>These trades, after costs</span><span><svg width="18" height="4" aria-hidden><path d="M1 2h16" stroke="var(--ink-3)" strokeWidth="2" strokeDasharray="4 3" /></svg>The same money in an S&P 500 index fund</span></div>}
    </>
  );
}
