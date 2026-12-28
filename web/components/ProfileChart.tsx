"use client";

import { useEffect, useRef, useState } from "react";
import { num } from "@/lib/format";
import { Seg } from "./ui";

const KINDS = [["volume", "Volume"], ["spread_bps", "Spread"], ["vol_2min_bps", "Volatility"]] as const;
type Kind = (typeof KINDS)[number][0];
const UNIT: Record<Kind, string> = { volume: "shares a minute", spread_bps: "bps", vol_2min_bps: "bps in 2 minutes" };
const compact = (v: number) => (v >= 1e6 ? `${num(v / 1e6, 1)}M` : v >= 1e4 ? `${num(v / 1e3)}K` : num(v, v > 0 && v < 10 ? 1 : 0));
const clock = (m: number) => `${String(Math.floor((570 + m) / 60)).padStart(2, "0")}:${String((570 + m) % 60).padStart(2, "0")}`;

/** What is normal for each minute of the day. The engine compares every second with this. */
export function ProfileChart({ p }: { p: Record<string, unknown> }) {
  const [kind, setKind] = useState<Kind>("volume");
  const [w, setW] = useState(600);
  const [at, setAt] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const o = new ResizeObserver(([e]) => setW(e.contentRect.width));
    o.observe(box.current!);
    return () => o.disconnect();
  }, []);
  const xs = p[kind] as number[];
  const H = 180, L = 48, T = 10, B = 24;
  const raw = Math.max(...xs) / 3 || 1, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((k) => k * mag).find((s) => s >= raw)!;
  const hi = Math.ceil(Math.max(...xs) / step) * step;
  const X = (m: number) => L + (m / 389) * (w - L - 4), Y = (v: number) => T + (1 - v / hi) * (H - T - B);
  const line = xs.map((v, m) => `${m ? "L" : "M"}${X(m).toFixed(1)} ${Y(v).toFixed(1)}`).join("");
  return (
    <div className="stack">
      <Seg label="Measure" value={kind} onChange={setKind} options={KINDS.map(([a, b]) => [a, b])} />
      <div className="chart" ref={box} style={{ height: H }}>
        <svg width={w} height={H} role="img" aria-label={`Normal ${kind} for each minute, highest ${compact(Math.max(...xs))} ${UNIT[kind]}`} onPointerLeave={() => setAt(null)}
          onPointerMove={(e) => setAt(Math.max(0, Math.min(389, Math.round(((e.nativeEvent.offsetX - L) / (w - L - 4)) * 389))))}>
          {Array.from({ length: Math.round(hi / step) + 1 }, (_, i) => i * step).map((v) => <g key={v}><line x1={L} x2={w} y1={Y(v)} y2={Y(v)} stroke="var(--line)" /><text x={L - 8} y={Y(v) + 4} textAnchor="end" fontSize="12" fill="var(--ink-3)">{compact(v)}</text></g>)}
          {[30, 120, 210, 300, 380].map((m) => <text key={m} x={X(m)} y={H - 6} textAnchor="middle" fontSize="12" fill="var(--ink-3)">{clock(m)}</text>)}
          <path d={`${line}L${X(389)} ${Y(0)}L${X(0)} ${Y(0)}Z`} fill="var(--series)" opacity="0.1" /><path d={line} fill="none" stroke="var(--series)" strokeWidth="2" strokeLinejoin="round" />
          {at !== null && <><line x1={X(at)} x2={X(at)} y1={T} y2={Y(0)} stroke="var(--line-strong)" /><circle cx={X(at)} cy={Y(xs[at])} r="4" fill="var(--series)" stroke="var(--surface)" strokeWidth="2" /></>}
        </svg>
        {at !== null && <div className="tip" style={{ left: Math.min(X(at) + 10, w - 170), top: 0 }}><b>{compact(xs[at])}</b> {UNIT[kind]}<br />{clock(at)} New York</div>}
      </div>
    </div>
  );
}
