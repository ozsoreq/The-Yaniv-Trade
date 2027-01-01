"use client";

import { useState, type ReactNode } from "react";
import { count, dayMonth, il, num, ny, pct, price, signed, signedPct, tone, usd } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { ChartOf, ChartsNow, Plays } from "@/lib/plays";
import { DayChart } from "./DayChart";
import { MoneyDialog } from "./MoneyDialog";
import { Failed, Info, Notice } from "./ui";

/** The chart reader in Mock: its money, what the charts say, and any chart of today with what it read from it. */
export function ChartReading({ by, night }: { by: Plays["by"]; /** How the nights of its money are shown. */ night: (n: Plays["night"]) => ReactNode }) {
  const { data: c, error, reload } = useData<ChartsNow>("/charts", 5_000);
  const [picked, pick] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const market = picked ?? c?.open[0]?.symbol ?? "QQQ";
  const { data: chart } = useData<Partial<ChartOf>>(c?.today ? `/charts/of/${market}` : null, 10_000);
  if (!c) return <Failed text={error} />;
  const change = c.money - c.began, used = c.open.reduce((s, x) => s + x.qty * x.entry_price, 0), open = c.open.reduce((s, x) => s + x.pnl, 0);
  const late = Math.round(c.delay_s / 60);
  return (
    <>
      {c.error && <Notice kind="warn">{c.error}</Notice>}
      <div className="cols">
        <section className="panel" aria-label="Money">
          <div className="panel-head"><h2>Money <Info label="How chart reading uses its money"><p>It divides its money into {c.places} equal parts, and each trade gets one of them, or what is free when that is less. It sells everything a quarter of an hour before the market closes.</p>{c.night && <p>At night all of the money works in the night strategy, which buys the same stocks as for the model. It sells them at the next open, before the first trade of the day. No dollar is ever used twice at the same time.</p>}</Info></h2>
            <button className="btn small" onClick={() => setAsking(true)}>Set money</button></div>
          <div><b className="play-money">{usd(c.money)}</b><br /><span className="small muted">Pretend money of this choice. <span className={tone(change)}>{signed(change)}</span> since it started with {usd(c.began, 0)}</span></div>
          <dl className="facts thirds">
            {c.night && <div><dt>In stocks overnight</dt><dd>{usd(c.overnight ?? 0)}</dd></div>}
            <div><dt>{c.night ? "In trades of the day" : "In trades"}</dt><dd>{usd(used)}{c.open.length > 0 && <> <span className={tone(open)}>{signed(open)}</span></>}</dd></div>
            <div><dt>Free</dt><dd>{usd(Math.max(0, c.money - used - (c.overnight ?? 0)))}</dd></div>
            {!c.night && <div><dt>Time for a decision</dt><dd>{c.speed ? `${num(c.speed.usual_ms, 2)} ms` : "–"}</dd></div>}
          </dl>
        </section>
        {c.lean === undefined ? null : <Balance c={c} lean={c.lean ?? 0} now={by === "lean"} />}
      </div>
      {c.night ? night(c.night) : <Notice>At night the money of chart reading can work in the night strategy too. The engine does not do that yet: in Fly, open the app and choose “Deploy now”.</Notice>}
      <section className="panel" aria-label="Chart">
        <div className="panel-head"><h2>{market} {c.today && <span className="muted">on {dayMonth(c.today)}</span>} <Info label="How the chart is read"><p><b>Balance points:</b> the average price that was paid today, yesterday’s close and today’s open. Above all three buyers have the upper hand, below all three sellers.</p><p><b>Bought above:</b> the price at which this fund has risen enough since yesterday. It is a share of what the fund itself usually moves in a day, so it is different for each one, and new every day.</p></Info></h2>
          <label className="field inline"><span className="sr">Chart to show</span><select value={market} onChange={(e) => pick(e.target.value)}>{c.markets.map((m) => <option key={m}>{m}</option>)}</select></label></div>
        {chart?.price?.length ? <DayChart c={chart as ChartOf} /> : <p className="empty">{c.today ? "There are no prices of this one today." : `The charts begin when the market opens, 09:30 New York${late ? `, and show up here ${late} minutes later` : ""}.`}</p>}
        {chart?.price?.length && chart.open ? <p className="small muted">Its balance points: {price(chart.balance![chart.balance!.length - 1])} is the average price paid today, {chart.yesterday ? `${price(chart.yesterday)} yesterday’s close` : "yesterday’s close is not comparable"}, and {price(chart.open)} today’s open.</p> : null}
        {c.speed && <p className="tiny">It decided {count(c.speed.decisions, "time")} today, once for every minute, and each time looked at all charts. That usually takes {num(c.speed.usual_ms, 2)} milliseconds, and never took more than {num(c.speed.slowest_ms, 2)}.{late > 0 && ` The free prices themselves arrive ${late} minutes late. Trades still get the price of the right moment.`}</p>}
      </section>
      {c.open.length > 0 && <section className="panel"><h2>Open now</h2><div className="scroll"><table className="fold three"><thead><tr><th>Stock</th><th>Opened</th><th className="n">Shares</th><th className="n">In</th><th className="n">Now</th><th className="n">Leaves at</th><th className="n">After costs</th><th>Why</th></tr></thead>
        <tbody>{c.open.map((x) => <tr key={x.symbol}><td><button className="link" onClick={() => pick(x.symbol)}>{x.symbol}</button>{x.side === "short" && " short"}</td><td data-k="Opened" title={`${il(x.entry_ts)} Israel`}>{ny(x.entry_ts, false)}</td><td className="n" data-k="Shares">{num(x.qty)}</td><td className="n" data-k="In">{price(x.entry_price)}</td><td className="n" data-k="Now">{price(x.price)}</td>
          <td className="n" data-k="Leaves at">{price(x.stop)}</td><td className={`n strong corner ${tone(x.pnl)}`}>{signed(x.pnl)}</td><td className="wide rest small muted" data-k="Why">It {x.reason}</td></tr>)}</tbody></table></div></section>}
      {c.charts.length > 0 && <section className="panel"><details><summary>All {c.charts.length} charts</summary><div className="scroll"><table className="fold three"><thead><tr><th>Market</th><th className="n">Price</th><th className="n">Today</th><th>Points</th><th className="n">Balance point</th><th className="n">Usual day</th></tr></thead>
        <tbody>{c.charts.map((x) => <tr key={x.market}><td><button className="link" onClick={() => pick(x.market)}>{x.market}</button></td><td className="n" data-k="Price">{price(x.price)}</td><td className={`n ${tone(x.change_pct ?? 0)}`} data-k="Today">{x.change_pct === null ? "–" : signedPct(x.change_pct)}</td><td className="corner">{x.points > 0 ? "Up" : x.points < 0 ? "Down" : "Mixed"}</td>
          <td className="n" data-k="Balance point">{price(x.balance)}</td><td className="n" data-k="Usual day">{x.usual_pct === undefined ? "–" : pct(x.usual_pct, 2)}</td></tr>)}</tbody></table></div></details></section>}
      {asking && <MoneyDialog title="Pretend money for chart reading" path="/charts/money" about="Chart reading starts again with this amount from the next whole day on, and the numbers count from there. What it holds now is let go without a result. Older trades stay in the log." money={c.began} onClose={() => setAsking(false)} done={reload} />}
    </>
  );
}

/** How far the market leans up, which decides whether it buys at all. */
function Balance({ c, lean, now }: { c: ChartsNow; lean: number; /** Not an older engine, which has other rules. */ now: boolean }) {
  const way = lean < 0 ? "down" : "up", of = (x: number) => pct(Math.abs(x) * 100, 0);
  const state = !c.today ? "Waits for the open" : c.over ? "Done for today" : c.open.length ? count(c.open.length, "open trade") : lean >= c.needs ? "Ready to buy" : "Waits";
  const done = c.finished + c.open.length;
  return (
    <section className="panel play" aria-label="Lean of the market">
      <div className="panel-head"><h2>Does the market lean up? <Info label="Why the lean matters"><p>While buyers and sellers agree on a price, a price that leaves it mostly comes back. On eight years of prices, buying only paid while the market as a whole leaned up, until that lean was gone.</p><p>Each chart adds two things: on which side of its three balance points it is (the average price paid today, yesterday’s close and today’s open), and how far it has moved since yesterday compared with its own usual day. The average of all charts is the lean.</p></Info></h2><span className={`tag ${c.open.length ? "good" : ""}`}>{state}</span></div>
      <div className="agree" role="img" aria-label={`The market leans ${of(lean)} ${way}`}><i style={{ left: `${(1 + c.leaves) * 50}%` }} /><i style={{ left: `${(1 + c.needs) * 50}%` }} />{c.today && <b style={{ left: `${(1 + lean) * 50}%` }} />}</div>
      <div className="agree-l small muted"><span>Down</span><span>In balance</span><span>Up</span></div>
      <p>{c.today ? `The market leans ${of(lean)} ${way}.` : "The first prices of the day are not here yet."}{now && <> From {of(c.needs)} up it buys {c.trades.join(", ")}, each one only after a rise of {of(c.lead)} of its own usual day. It sells when the lean falls below {of(c.leaves)}, or when a trade loses {of(c.wrong ?? 0)} of a usual day of that fund.</>}</p>
      {c.today && <p className="small muted">{done ? `${count(done, "trade")} today${c.open.length ? `, ${num(c.finished)} of them over` : ""}.` : "No trade yet today. On some days there is none."}</p>}
    </section>
  );
}
