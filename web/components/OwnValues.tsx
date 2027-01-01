"use client";

import { useState } from "react";
import { day, num, pct } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { Brain, OwnNumbers, OwnRow } from "@/lib/plays";
import { Info } from "./ui";

const P = ({ now, before }: { now: number | null; before: number | null }) => (now === null ? <span className="muted">–</span> : <>{pct(now, 2)}{before !== null && <><br /><span className="small muted">before {pct(before, 2)}</span></>}</>);

/** The same rule gives every market its own distances. They are worked out again every evening. */
export function OwnValues({ rows, brain, newest }: { rows: OwnRow[] | undefined; brain: Brain; newest: string }) {
  const [all, setAll] = useState(false);
  if (!rows?.length) return null;
  const charts = brain !== "model", used = rows.filter((r) => (charts ? r.charts : r.day));
  const list = [...(all ? rows : used.length ? used : rows)].sort((a, b) => (b.now.usual ?? 0) - (a.now.usual ?? 0));
  const cell = (r: OwnRow, k: keyof OwnNumbers, name: string) => <td className="n" data-k={name}><P now={r.now[k]} before={r.before[k]} /></td>;
  return (
    <section className="panel" aria-label="Each stock’s own values">
      <div className="panel-head"><h2>Each stock’s own values <Info label="Why every stock has its own values"><p>A calm fund and a jumpy stock need different distances. So every distance is a share of what this market itself usually moves, and not one fixed percentage for all.</p><p>The usual move comes from its last 14 trading days. It is worked out again every evening, so each value changes every day. “Before” is what it was a day earlier.</p></Info></h2><span className="tag">After {day(newest, false)}</span></div>
      <p className="muted">{charts ? "How far each fund must rise before it is bought, and how far it may fall before the loss is cut." : "How far each market must rise before the day strategy buys it. It looks at the time of day too, so noon is an example."}</p>
      <div className="scroll"><table className="fold three"><thead><tr><th>Market</th><th className="n">Usual move in a day</th>{charts ? <><th className="n">Bought after a rise of</th><th className="n">Loss is cut at</th></> : <><th className="n">Bought at noon after a rise of</th><th className="n">× its usual move</th></>}<th className="n">Cost of an order</th></tr></thead>
        <tbody>{list.map((r) => <tr key={r.market}><td><b>{r.market}</b></td>{cell(r, "usual", "Usual move")}
          {charts ? <>{cell(r, "needs", "Bought after")}{cell(r, "stop", "Loss cut at")}</> : <>{cell(r, "rise", "Bought after")}<td className="n" data-k="× usual">{num(r.now.times, 2)}</td></>}
          <td className="n" data-k="Order cost">{pct(r.cost / 100, 4)}</td></tr>)}</tbody></table></div>
      {used.length > 0 && used.length < rows.length && <button className="link" onClick={() => setAll(!all)}>{all ? "Show only what is traded now" : `Show all ${rows.length} markets`}</button>}
    </section>
  );
}

type Stock = { symbol: string; move: number; stop: number; target: number; even: number; trail: number; near: number; hold_s: number; spread: number; widest: number };

/** What the settings of the five-minute trades come to for each stock. An older engine does not send it. */
export function StockSettings({ version }: { version: number }) {
  const { data } = useData<{ as_of: string | null; stocks: Stock[] }>(`/capabilities/stocks?v=${version}`, 300_000);
  if (!data?.stocks?.length) return null;
  const p = (bps: number) => pct(bps / 100, 2);
  return (
    <section className="panel" aria-label="What this means for each stock">
      <div className="panel-head"><h2>What this means for each stock <Info label="Why every stock has its own values"><p>The settings say how many times the usual move of a stock each distance is. A jumpy stock gets more room and less time, a calm one less room and more time.</p><p>The usual move comes from its last 20 trading days, so these values change every day. If you set a distance for a single stock yourself, it stays exactly as you set it.</p></Info></h2>{data.as_of && <span className="tag">Prices up to {day(data.as_of, false)}</span>}</div>
      <div className="scroll"><table className="fold three"><thead><tr><th>Stock</th><th className="n">Usual move in 2 minutes</th><th className="n">Stop loss</th><th className="n">Profit target</th><th className="n">Trailing stop</th><th className="n">Longest time</th></tr></thead>
        <tbody>{[...data.stocks].sort((a, b) => b.move - a.move).map((s) => <tr key={s.symbol}><td><b>{s.symbol}</b></td><td className="n" data-k="Usual move">{p(s.move)}</td><td className="n" data-k="Stop loss">{p(s.stop)}</td><td className="n" data-k="Profit target">{p(s.target)}</td><td className="n" data-k="Trailing stop">{p(s.trail)}</td><td className="n" data-k="Longest time">{num(s.hold_s / 60, 1)} min</td></tr>)}</tbody></table></div>
    </section>
  );
}
