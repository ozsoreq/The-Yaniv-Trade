"use client";

import { useMemo } from "react";
import { api, save } from "@/lib/api";
import { SETUPS, count, num, ny } from "@/lib/format";
import { useAction } from "@/lib/hooks";
import type { Channel } from "@/lib/socket";
import type { Capabilities, Decision, LogItem, Results, Status } from "@/lib/types";
import { Icon } from "./ui";

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);

/** The most frequent first. */
function tally(xs: string[]): [string, number][] {
  const n = new Map<string, number>();
  for (const x of xs) n.set(x, (n.get(x) ?? 0) + 1);
  return [...n].sort((a, b) => b[1] - a[1]);
}

/** How many chances the session saw, and what stopped it from buying. */
export function WhyNot({ ch }: { ch: Channel }) {
  const seen = useMemo(() => ch.log.filter((m): m is Extract<LogItem, { t: "decision" }> => m.t === "decision").map((m) => m.r), [ch.log]);
  const v = ch.view;
  if (!v) return null;
  const skipped = tally(seen.filter((d) => d.decision.action === "SKIP").map((d) => d.decision.why));
  const taken = seen.filter((d) => d.decision.action !== "SKIP").length;
  const now = tally(Object.values(v.stocks).map((t) => t.why || "waiting for a signal"));
  const n = Object.keys(v.stocks).length;
  return (
    <section className="panel">
      <h2>Why it buys or not</h2>
      <p>{seen.length ? <>It saw <b>{count(seen.length, "possible trade")}</b> lately and took <b>{num(taken)}</b>.</> : "It has not seen a possible trade yet. No stock made a move that fits one of the setups."}</p>
      <div className="cols">
        <div className="stack"><h3>The {n} stocks right now</h3><ul className="lines">{now.map(([why, k]) => <li key={why}><span>{cap(why)}</span><span className="tag">{k} of {n}</span></li>)}</ul></div>
        <div className="stack"><h3>Why possible trades were skipped</h3>{skipped.length ? <ul className="lines">{skipped.slice(0, 6).map(([why, k]) => <li key={why}><span>{cap(why)}</span><span className="tag">{num(k)}×</span></li>)}</ul> : <p className="muted">None were skipped.</p>}</div>
      </div>
    </section>
  );
}

/** Always there, because it matters most when nothing seems to happen. */
export function LogButton({ ch, status }: { ch: Channel; status: Status }) {
  const { error, busy, run } = useAction();
  return <>
    {error && <span className="small down" role="alert"><Icon name="warn" size={14} /> {error}</span>}
    <button className="btn" disabled={busy} title="What the engine saw and decided today, in one file. Send it to Claude when something looks wrong." onClick={() => void run(() => download(ch, status))}>{busy ? "Preparing…" : "Download log"}</button>
  </>;
}

/** One file with everything that is needed to find out what a session did. No keys are in it, because the website never has them. */
async function download(ch: Channel, status: Status) {
  const get = (path: string) => api.get<unknown>(path).catch((e: Error) => ({ error: e.message }));
  const week = new Date(Date.now() - 7 * 864e5).toISOString().slice(0, 10);
  const [results, decisions, modes, caps, stock] = await Promise.all([get(`/results?mode=${status.mode}&start=${week}`), get("/decisions"), get("/modes"), get("/capabilities"), get("/stocks/NVDA")]);
  const c = caps as Partial<Capabilities>;
  const p = (stock as { profile?: { days?: number; as_of?: string } | null }).profile;
  const rows = Array.isArray(decisions) ? (decisions as Decision[]) : [];
  const v = ch.view;
  const part = (title: string, x: unknown) => `### ${title}\n${typeof x === "string" ? x : JSON.stringify(x, null, 1)}\n`;
  const line = (d: Decision) => [ny(d.ts), d.symbol, SETUPS[d.decision.setup] ?? d.decision.setup, d.decision.side, d.decision.action, `expected ${d.decision.expected_move_bps}`, `cost ${d.decision.cost_bps}`, d.decision.why, d.decision.signal].join(" | ");
  save([
    `A ${status.mode === "live" ? "live" : "mock"} session, written at ${new Date().toISOString()}. ${v ? `The session's own clock: ${ny(v.ts)} New York.` : "No session is running."}`,
    part("Stocks right now", v ? Object.entries(v.stocks).map(([s, t]) => `${s}: ${t.why || "waiting for a signal"} ${JSON.stringify({ ...t, why: undefined })}`).join("\n") : "None."),
    part("Session", v ? { ...v, stocks: undefined } : "Not running."),
    part("Engine", status),
    part("Normal behavior that is stored for NVDA", p ? { days: p.days, as_of: p.as_of } : "none"),
    part("Risk modes", modes),
    part("Settings in use", { version: c.version, doc: c.doc }),
    part("Days and all trades of the last 7 days", "trades" in (results as object) ? [...(results as Results).days, ...(results as Results).trades].map((x) => JSON.stringify(x)).join("\n") || "None." : results),
    part("Newest decisions, at most 200", Array.isArray(decisions) ? rows.map(line).join("\n") || "None." : decisions),
    part("What happened", ch.log.filter((m) => m.t !== "decision").map((m) => JSON.stringify(m)).join("\n") || "Nothing."),
  ].join("\n"), `${status.mode === "live" ? "live" : "mock"}-log.txt`);
}
