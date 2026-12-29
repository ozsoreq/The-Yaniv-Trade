"use client";

import { useEffect, useRef, useState } from "react";
import { ENGINE, getToken, setToken } from "./api";
import type { LogItem, Trade, View } from "./types";

type Handler = (m: any) => void; // eslint-disable-line @typescript-eslint/no-explicit-any

/** One connection for the whole app. It reconnects by itself and asks for its channels again. */
class Socket {
  private ws: WebSocket | null = null;
  private handlers = new Map<string, Set<Handler>>();
  private wait = 500;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private listeners = new Set<(up: boolean) => void>();
  private away: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    if (typeof document === "undefined") return;
    // A forgotten tab in the background must not keep the engine awake
    document.addEventListener("visibilitychange", () => {
      clearTimeout(this.away);
      if (document.hidden) this.away = setTimeout(() => this.close(), 300_000);
      else if (!this.ws && this.handlers.size) this.open();
    });
  }

  up = false;

  subscribe(ch: string, fn: Handler): () => void {
    const first = !this.handlers.has(ch);
    if (first) this.handlers.set(ch, new Set());
    this.handlers.get(ch)!.add(fn);
    if (!this.ws) this.open();
    else if (this.up) this.send({ sub: [ch] }); // also when known already: the new listener needs a snapshot
    return () => {
      const s = this.handlers.get(ch);
      s?.delete(fn);
      if (s && !s.size) {
        this.handlers.delete(ch);
        this.send({ unsub: [ch] });
        if (!this.handlers.size) this.close();
      }
    };
  }

  onState(fn: (up: boolean) => void) {
    this.listeners.add(fn);
    fn(this.up);
    return () => { this.listeners.delete(fn); };
  }

  private setUp(up: boolean) {
    this.up = up;
    this.listeners.forEach((f) => f(up));
  }

  private send(m: object) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(m));
  }

  private open() {
    clearTimeout(this.timer);
    const token = getToken();
    const ws = (this.ws = new WebSocket(`${ENGINE.replace(/^http/, "ws")}/ws`));
    ws.onopen = () => {
      this.wait = 500;
      ws.send(JSON.stringify({ token }));
      ws.send(JSON.stringify({ sub: [...this.handlers.keys()] }));
      this.setUp(true);
    };
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data);
      this.handlers.get(m.ch)?.forEach((f) => f(m));
    };
    ws.onclose = (e) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.setUp(false);
      if (e.code === 4401) { // the session ended. When this tab ended the others, its new one arrives within a moment
        this.timer = setTimeout(() => { if (getToken() === token) setToken(""); else if (this.handlers.size) this.open(); }, 1500);
        return;
      }
      if (this.handlers.size) this.timer = setTimeout(() => this.open(), (this.wait = Math.min(this.wait * 2, 10_000)));
    };
  }

  private close() {
    clearTimeout(this.timer);
    const ws = this.ws;
    this.ws = null;
    this.setUp(false);
    ws?.close();
  }
}

export const socket = new Socket();

export type Series = { t: number[]; p: number[] };
export type Channel = {
  view: View | null; px: Record<string, Series>; log: LogItem[]; trades: Trade[]; day: { day: string; open_ts: number; close_ts: number } | null;
  progress: { text: string; done?: number; total?: number; nets?: number[] } | null; speed: number; paused: boolean; drill: string | null;
  over: string | null; gone: boolean; ready: boolean;
};
const empty = (): Channel => ({ view: null, px: {}, log: [], trades: [], day: null, progress: null, speed: 1, paused: false, drill: null, over: null, gone: false, ready: false });
const KEEP = 1800;
const tradesIn = (log: LogItem[]) => log.flatMap((m) => (m.t === "trade" ? [m.r] : []));

function push(px: Record<string, Series>, sym: string, t: number, p: number) {
  const s = (px[sym] ??= { t: [], p: [] });
  if (s.t.length && t <= s.t[s.t.length - 1]) return;
  s.t.push(t);
  s.p.push(p);
  if (s.t.length > KEEP + 300) { s.t.splice(0, 300); s.p.splice(0, 300); }
}

/** Follow the live engine ("live") or one test ("test:<id>"). Prices are kept outside React and drawn on canvas. */
export function useChannel(ch: string | null): Channel & { connected: boolean } {
  const ref = useRef<Channel>(empty());
  const [, redraw] = useState(0);
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    if (!ch) return;
    ref.current = empty();
    let queued = false;
    const show = () => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(() => { queued = false; redraw((n) => n + 1); });
    };
    const off = socket.subscribe(ch, (m) => {
      const c = ref.current;
      switch (m.t) {
        case "snapshot": {
          const tick = m.tick ?? m;
          const px: Record<string, Series> = {};
          for (const [s, rows] of Object.entries((m.px ?? {}) as Record<string, [number, number][]>)) px[s] = { t: rows.map((r) => r[0]), p: rows.map((r) => r[1]) };
          ref.current = { ...empty(), view: tick.view ?? null, px, log: m.log ?? [], trades: m.trades ?? tradesIn(m.log ?? []), day: m.day ?? null, progress: m.progress ?? null,
            speed: tick.speed ?? 1, paused: tick.paused ?? false, drill: tick.drill ?? null, ready: true };
          break;
        }
        case "gone": c.gone = c.ready = true; break;
        case "tick":
          c.view = m.view;
          if (m.speed !== undefined) { c.speed = m.speed; c.paused = m.paused; c.drill = m.drill; }
          for (const [s, xs] of Object.entries(m.px as Record<string, number[]>)) xs.forEach((p, i) => push(c.px, s, m.t0 + i, p));
          break;
        case "start_day": c.day = m; c.px = {}; c.view = null; break;
        case "progress": c.progress = m; break;
        case "done": c.over = m.status; break;
        case "trade": case "decision": case "note": case "fill": case "drill":
          c.log = [...c.log.slice(-399), m];
          if (m.t === "trade") c.trades = [...c.trades, m.r];
          break;
      }
      show();
    });
    const offState = socket.onState(setConnected);
    return () => { off(); offState(); };
  }, [ch]);
  return { ...ref.current, connected };
}
