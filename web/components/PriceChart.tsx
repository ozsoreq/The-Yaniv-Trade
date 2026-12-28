"use client";

import { useEffect, useRef, useState } from "react";
import { il, ny, price, usd } from "@/lib/format";
import { arrows } from "./charts";
import type { Series } from "@/lib/socket";

export type Marker = { ts: number; price: number; kind: "entry" | "gain" | "loss"; side: "long" | "short"; text: string };
export type Level = { price: number; label: string };
type Hover = { x: number; y: number; ts: number; p: number; marker?: Marker } | null;

const css = (el: Element, v: string) => getComputedStyle(el).getPropertyValue(v).trim();

function ticks(lo: number, hi: number, n: number) {
  const raw = (hi - lo) / n;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => s >= raw) ?? raw;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v);
  return out;
}

/** One-second prices with entry and exit markers. `small` draws only the line, for the tiles. */
export function PriceChart({ series, markers = [], levels = [], height = 300, span = 600, small = false, label }: {
  series?: Series; markers?: Marker[]; levels?: Level[]; height?: number; span?: number; small?: boolean; label: string;
}) {
  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(0);
  const [mouse, setMouse] = useState<number | null>(null);
  const [scheme, setScheme] = useState(0);
  const [hover, setHover] = useState<Hover>(null);

  useEffect(() => {
    const o = new ResizeObserver(([e]) => setWidth(Math.round(e.contentRect.width)));
    o.observe(box.current!);
    const m = matchMedia("(prefers-color-scheme: dark)");
    const f = () => setScheme((n) => n + 1);
    m.addEventListener("change", f);
    const chosen = new MutationObserver(f); // the theme button
    chosen.observe(document.documentElement, { attributeFilter: ["data-theme"] });
    return () => { o.disconnect(); chosen.disconnect(); m.removeEventListener("change", f); };
  }, []);

  const last = series?.t.at(-1) ?? 0;
  const n = series?.t.length ?? 0;
  useEffect(() => {
    const c = canvas.current;
    if (!c || !width) return;
    const g = c.getContext("2d")!;
    const dpr = window.devicePixelRatio || 1;
    c.width = width * dpr;
    c.height = height * dpr;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, width, height);
    if (!series || n < 2) { setHover(null); return; }
    const right = small ? 5 : 62, top = small ? 5 : 14, bottom = small ? 5 : 40;
    const t1 = last, t0 = Math.max(series.t[0], t1 - span);
    let a = series.t.findIndex((t) => t >= t0);
    if (a < 0) a = 0;
    const shown = markers.filter((m) => m.ts >= t0 && m.ts <= t1);
    let lo = Infinity, hi = -Infinity;
    for (let i = a; i < n; i++) { lo = Math.min(lo, series.p[i]); hi = Math.max(hi, series.p[i]); }
    for (const m of shown) { lo = Math.min(lo, m.price); hi = Math.max(hi, m.price); }
    for (const l of levels) { lo = Math.min(lo, l.price); hi = Math.max(hi, l.price); }
    const pad = Math.max((hi - lo) * 0.08, hi * 0.0002);
    lo -= pad; hi += pad;
    const w = width - right, h = height - bottom;
    // A run that has just begun fills in from the left rather than stretching a few seconds across
    const width_s = small || t1 - t0 >= 60 ? Math.max(t1 - t0, 1) : 60;
    const X = (t: number) => ((t - t0) / width_s) * (w - 4) + 2;
    const Y = (p: number) => top + (1 - (p - lo) / (hi - lo)) * (h - top);
    const font = `12px ${getComputedStyle(c).fontFamily}`;
    g.font = font;
    g.textBaseline = "middle";

    if (!small) {
      g.strokeStyle = css(c, "--line"); g.fillStyle = css(c, "--ink-3"); g.lineWidth = 1;
      for (const v of ticks(lo, hi, 5)) {
        const y = Math.round(Y(v)) + 0.5;
        g.beginPath(); g.moveTo(0, y); g.lineTo(w, y); g.stroke();
        if (levels.every((l) => Math.abs(Y(l.price) - y) > 14) && Math.abs(Y(series.p[n - 1]) - y) > 14) g.fillText(price(v), w + 8, y);
      }
      const step = [10, 15, 30, 60, 120, 180, 300, 600, 900, 1800].find((s) => width_s / s <= Math.max(3.4, w / 110)) ?? 3600;
      g.textAlign = "center";
      for (let t = Math.ceil(t0 / step) * step; t <= t0 + width_s; t += step) {
        const x = X(t);
        if (x < 26 || x > w - 26) continue;
        g.fillStyle = css(c, "--ink-2"); g.fillText(ny(t, step < 60), x, h + 13);
        g.fillStyle = css(c, "--ink-3"); g.fillText(il(t), x, h + 29);
      }
      g.textAlign = "left";
      const used: number[] = [Y(series.p[n - 1])];
      for (const l of levels) {
        const y = Y(l.price);
        g.strokeStyle = css(c, "--ink-2"); g.lineWidth = 1.5; g.setLineDash([6, 4]);
        g.beginPath(); g.moveTo(0, y); g.lineTo(w, y); g.stroke(); g.setLineDash([]);
        g.fillStyle = css(c, "--ink-2");
        if (used.every((u) => Math.abs(u - y) > 13)) { g.fillText(price(l.price), w + 8, y); used.push(y); }
      }
    }
    g.strokeStyle = css(c, "--series"); g.lineWidth = small ? 1.5 : 2; g.lineJoin = g.lineCap = "round";
    g.beginPath();
    for (let i = a; i < n; i++) {
      const x = X(series.t[i]), y = Y(series.p[i]);
      if (i === a || series.t[i] - series.t[i - 1] > 15) g.moveTo(x, y); else g.lineTo(x, y);
    }
    g.stroke();
    const surface = css(c, "--surface");
    if (!small) for (const l of levels) { // over the line, so that they stay readable
      const y = Y(l.price);
      g.font = font; g.textAlign = "left";
      g.fillStyle = surface; g.fillRect(4, y - 17, g.measureText(l.label).width + 6, 15);
      g.fillStyle = css(c, "--ink-2"); g.fillText(l.label, 7, y - 9);
    }
    for (const m of shown) {
      const x = X(m.ts), y = Y(m.price), r = small ? 4.5 : 7;
      g.beginPath();
      if (m.kind === "entry") {
        const d = m.side === "long" ? 1 : -1; // points the way we expect the price to go
        g.moveTo(x, y - d * r); g.lineTo(x + r, y + d * r * 0.8); g.lineTo(x - r, y + d * r * 0.8); g.closePath();
        g.fillStyle = css(c, "--ink");
      } else {
        g.arc(x, y, r * 0.85, 0, 7);
        g.fillStyle = css(c, m.kind === "gain" ? "--good-mark" : "--bad-mark");
      }
      g.lineWidth = small ? 2 : 4; g.strokeStyle = surface; g.stroke(); g.fill();
      if (!small && m.kind !== "entry") { // the sign, so the color is not the only clue
        g.strokeStyle = "#fff"; g.lineWidth = 1.6; g.beginPath(); g.moveTo(x - 3, y); g.lineTo(x + 3, y);
        if (m.kind === "gain") { g.moveTo(x, y - 3); g.lineTo(x, y + 3); }
        g.stroke();
      }
    }
    const lx = X(last), ly = Y(series.p[n - 1]);
    g.beginPath(); g.arc(lx, ly, small ? 2.5 : 4, 0, 7); g.lineWidth = small ? 2 : 4; g.strokeStyle = surface; g.stroke(); g.fillStyle = css(c, "--series"); g.fill();
    if (!small) { g.font = `600 ${font}`; g.fillStyle = css(c, "--ink"); g.fillText(price(series.p[n - 1]), w + 8, ly); }

    if (mouse === null || small) { setHover(null); return; }
    const want = t0 + ((mouse - 2) / (w - 4)) * width_s;
    let i = a;
    while (i < n - 1 && Math.abs(series.t[i + 1] - want) <= Math.abs(series.t[i] - want)) i++;
    const x = X(series.t[i]), y = Y(series.p[i]);
    g.strokeStyle = css(c, "--line-strong"); g.lineWidth = 1; g.beginPath(); g.moveTo(x, top); g.lineTo(x, h); g.stroke();
    g.beginPath(); g.arc(x, y, 4, 0, 7); g.lineWidth = 4; g.strokeStyle = surface; g.stroke(); g.fillStyle = css(c, "--series"); g.fill();
    const marker = shown.map((m) => ({ m, d: Math.abs(X(m.ts) - mouse) })).filter((q) => q.d < 12).sort((p, q) => p.d - q.d)[0]?.m;
    setHover({ x, y, ts: series.t[i], p: series.p[i], marker });
  }, [series, n, last, width, height, span, small, mouse, scheme, JSON.stringify(markers), JSON.stringify(levels)]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="chart" style={{ height }} ref={box}>
      <canvas ref={canvas} role="img" aria-label={label} tabIndex={small ? undefined : 0} onBlur={() => setMouse(null)}
        onKeyDown={small ? undefined : arrows(mouse, width - 66, setMouse, 6)}
        onPointerMove={small ? undefined : (e) => setMouse(e.nativeEvent.offsetX)} onPointerLeave={small ? undefined : () => setMouse(null)} />
      {hover && (
        <div className="tip" style={{ left: Math.min(Math.max(hover.x + 12, 0), width - 190), top: 6 }}>
          <b>{usd(hover.p)}</b><br />{ny(hover.ts)} New York · {il(hover.ts)} Israel{hover.marker && <><br />{hover.marker.text}</>}
        </div>
      )}
      {!small && n < 2 && <div className="empty" style={{ position: "absolute", inset: 0, alignContent: "center" }}>Waiting for prices</div>}
    </div>
  );
}

export const MarkerLegend = () => (
  <div className="legend">
    <span><svg width="12" height="12" viewBox="0 0 12 12" aria-hidden><path d="M6 1l5 9H1z" fill="var(--ink)" /></svg>Entry</span>
    <span><svg width="12" height="12" viewBox="0 0 12 12" aria-hidden><circle cx="6" cy="6" r="5.5" fill="var(--good-mark)" /><path d="M3.5 6h5M6 3.5v5" stroke="#fff" strokeWidth="1.4" /></svg>Exit with a gain</span>
    <span><svg width="12" height="12" viewBox="0 0 12 12" aria-hidden><circle cx="6" cy="6" r="5.5" fill="var(--bad-mark)" /><path d="M3.5 6h5" stroke="#fff" strokeWidth="1.4" /></svg>Exit with a loss</span>
  </div>
);
