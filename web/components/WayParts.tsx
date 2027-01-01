"use client";

import { useState, type ReactNode } from "react";
import { dayMonth, il, num, ny, price, signed, tone, usd } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { ChartOf, WayNow } from "@/lib/plays";
import { DayChart } from "./DayChart";
import { MoneyDialog } from "./MoneyDialog";
import { Info } from "./ui";

/** What chart reading and the live model have in common on the Mock screen: money of their own, a chart of today, and what they hold. */
export function WayMoney({ c, name, path, reload }: { c: WayNow; name: string; path: string; reload: () => Promise<void> }) {
  const [asking, setAsking] = useState(false);
  const change = c.money - c.began, used = c.open.reduce((s, x) => s + x.qty * x.entry_price, 0), open = c.open.reduce((s, x) => s + x.pnl, 0);
  return (
    <section className="panel" aria-label="Money">
      <div className="panel-head"><h2>Money <Info label={`How ${name} uses its money`}><p>It divides its money into {c.places} equal parts, and each trade gets one of them, or what is free when that is less. It sells everything a quarter of an hour before the market closes.</p>{c.night && <p>At night all of the money works in the night strategy, which buys the same stocks as for the model. It sells them at the next open, before the first trade of the day. No dollar is ever used twice at the same time.</p>}</Info></h2>
        <button className="btn small" onClick={() => setAsking(true)}>Set money</button></div>
      <div><b className="play-money">{usd(c.money)}</b><br /><span className="small muted">Pretend money of this choice. <span className={tone(change)}>{signed(change)}</span> since it started with {usd(c.began, 0)}</span></div>
      <dl className="facts thirds">
        {c.night && <div><dt>In stocks overnight</dt><dd>{usd(c.overnight ?? 0)}</dd></div>}
        <div><dt>{c.night ? "In trades of the day" : "In trades"}</dt><dd>{usd(used)}{c.open.length > 0 && <> <span className={tone(open)}>{signed(open)}</span></>}</dd></div>
        <div><dt>Free</dt><dd>{usd(Math.max(0, c.money - used - (c.overnight ?? 0)))}</dd></div>
        {!c.night && <div><dt>Time for a decision</dt><dd>{c.speed ? `${num(c.speed.usual_ms, 2)} ms` : "–"}</dd></div>}
      </dl>
      {asking && <MoneyDialog title={`Pretend money for ${name}`} path={`${path}/money`} about={`${name[0].toUpperCase()}${name.slice(1)} starts again with this amount from the next whole day on, and the numbers count from there. What it holds now is let go without a result. Older trades stay in the log.`} money={c.began} onClose={() => setAsking(false)} done={reload} />}
    </section>
  );
}

/** Any chart of today with the trades in it. */
export function TodayChart({ c, path, market, pick, info, children }: { c: WayNow; path: string; market: string; pick: (m: string) => void; info?: ReactNode; children?: ReactNode }) {
  const { data: chart } = useData<Partial<ChartOf>>(c.today ? `${path}/of/${market}` : null, 10_000);
  const late = Math.round(c.delay_s / 60);
  return (
    <section className="panel" aria-label="Chart">
      <div className="panel-head"><h2>{market} {c.today && <span className="muted">on {dayMonth(c.today)}</span>} {info && <Info label="How the chart is read">{info}</Info>}</h2>
        <label className="field inline"><span className="sr">Chart to show</span><select value={market} onChange={(e) => pick(e.target.value)}>{c.markets.map((m) => <option key={m}>{m}</option>)}</select></label></div>
      {chart?.price?.length ? <DayChart c={chart as ChartOf} /> : <p className="empty">{c.today ? "There are no prices of this one today." : `The charts begin when the market opens, 09:30 New York${late ? `, and show up here ${late} minutes later` : ""}.`}</p>}
      {chart?.price?.length && chart.open ? <p className="small muted">Its balance points: {price(chart.balance![chart.balance!.length - 1])} is the average price paid today, {chart.yesterday ? `${price(chart.yesterday)} yesterday’s close` : "yesterday’s close is not comparable"}, and {price(chart.open)} today’s open.</p> : null}
      {children}
    </section>
  );
}

export function OpenNow({ c, pick }: { c: WayNow; pick: (m: string) => void }) {
  if (!c.open.length) return null;
  const stops = c.open.some((x) => x.stop !== null);
  return <section className="panel" aria-label="Open now"><h2>Open now</h2><div className="scroll"><table className="fold three"><thead><tr><th>Stock</th><th>Opened</th><th className="n">Shares</th><th className="n">In</th><th className="n">Now</th>{stops && <th className="n">Leaves at</th>}<th className="n">After costs</th><th>Why</th></tr></thead>
    <tbody>{c.open.map((x) => <tr key={`${x.symbol}-${x.entry_ts}`}><td><button className="link" onClick={() => pick(x.symbol)}>{x.symbol}</button>{x.side === "short" && " short"}</td><td data-k="Opened" title={`${il(x.entry_ts)} Israel`}>{ny(x.entry_ts, false)}</td><td className="n" data-k="Shares">{num(x.qty)}</td><td className="n" data-k="In">{price(x.entry_price)}</td><td className="n" data-k="Now">{price(x.price)}</td>
      {stops && <td className="n" data-k="Leaves at">{x.stop === null ? "–" : price(x.stop)}</td>}<td className={`n strong corner ${tone(x.pnl)}`}>{signed(x.pnl)}</td><td className="wide rest small muted" data-k="Why">It {x.reason}</td></tr>)}</tbody></table></div></section>;
}
