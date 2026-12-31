"use client";

import { useState, type ReactNode } from "react";
import { count, dayMonth, il, num, ny, pct, price, signed, signedPct, tone, usd } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { ChartOf, ChartsNow, Plays, Style } from "@/lib/plays";
import { DayChart } from "./DayChart";
import { MoneyDialog } from "./MoneyDialog";
import { Failed, Info, Notice } from "./ui";

/** The chart reader in Mock: its money, what the charts say, and any chart of today with what it read from it. */
export function ChartReading({ style, night }: { style: Style; /** How the nights of its money are shown. */ night: (n: Plays["night"]) => ReactNode }) {
  const { data: c, error, reload } = useData<ChartsNow>(`/charts?style=${style}`, 5_000);
  const [picked, pick] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const market = picked ?? c?.open[0]?.symbol ?? "QQQ";
  const { data: chart } = useData<Partial<ChartOf>>(c?.today ? `/charts/of/${market}?style=${style}` : null, 10_000);
  if (!c) return <Failed text={error} />;
  const change = c.money - c.began, used = c.open.reduce((s, x) => s + x.qty * x.entry_price, 0), open = c.open.reduce((s, x) => s + x.pnl, 0);
  const late = Math.round(c.delay_s / 60);
  return (
    <>
      {c.error && <Notice kind="warn">{c.error}</Notice>}
      <div className="cols">
        <section className="panel" aria-label="Money">
          <div className="panel-head"><h2>Money <Info label="How chart reading uses its money"><p>It divides its money into {c.places} equal parts, and each trade gets one of them. {c.hold ? `It closes every trade after ${c.hold} minutes.` : "It closes everything ten minutes before the market does."}</p>{c.night && <p>At night all of the money works in the night strategy, which buys the same stocks as for the model. It sells them at the next open, before the first trade of the day. No dollar is ever used twice at the same time.</p>}</Info></h2>
            <button className="btn small" onClick={() => setAsking(true)}>Set money</button></div>
          <div><b className="play-money">{usd(c.money)}</b><br /><span className="small muted">Pretend money of this choice. <span className={tone(change)}>{signed(change)}</span> since it started with {usd(c.began, 0)}</span></div>
          <dl className="facts thirds">
            {c.night && <div><dt>In stocks overnight</dt><dd>{usd(c.overnight ?? 0)}</dd></div>}
            <div><dt>{c.night ? "In trades of the day" : "In trades"}</dt><dd>{usd(used)}{c.open.length > 0 && <> <span className={tone(open)}>{signed(open)}</span></>}</dd></div>
            <div><dt>Free</dt><dd>{usd(Math.max(0, c.money - used - (c.overnight ?? 0)))}</dd></div>
            {!c.night && <div><dt>Time for a decision</dt><dd>{c.speed ? `${num(c.speed.usual_ms, 2)} ms` : "–"}</dd></div>}
          </dl>
        </section>
        {c.needs === null ? <Breaks c={c} /> : <Agreement c={c} needs={c.needs} />}
      </div>
      {c.night ? night(c.night) : <Notice>At night the money of chart reading can work in the night strategy too. The engine does not do that yet: in Fly, open the app and choose “Deploy now”.</Notice>}
      <section className="panel" aria-label="Chart">
        <div className="panel-head"><h2>{market} {c.today && <span className="muted">on {dayMonth(c.today)}</span>} <Info label="How the chart is read"><p><b>Balance point:</b> the average price that was paid today. Above it buyers have the upper hand, below it sellers.</p><p><b>Turning points:</b> highs and lows after which the price went back by a good part of what it usually moves in a day.</p><p><b>Support and resistance:</b> the nearest price below and above at which it turned before, or the edge of yesterday or of the first half hour.</p><p>From the turning points it also reads double tops and bottoms, head and shoulders, and triangles.</p></Info></h2>
          <label className="field inline"><span className="sr">Chart to show</span><select value={market} onChange={(e) => pick(e.target.value)}>{c.markets.map((m) => <option key={m}>{m}</option>)}</select></label></div>
        {chart?.price?.length ? <DayChart c={chart as ChartOf} /> : <p className="empty">{c.today ? "There are no prices of this one today." : `The charts begin when the market opens, 09:30 New York${late ? `, and show up here ${late} minutes later` : ""}.`}</p>}
        {c.speed && <p className="tiny">It decided {count(c.speed.decisions, "time")} today, once for every minute, and each time looked at all charts. That usually takes {num(c.speed.usual_ms, 2)} milliseconds, and never took more than {num(c.speed.slowest_ms, 2)}.{late > 0 && ` The free prices themselves arrive ${late} minutes late. Trades still get the price of the right moment.`}</p>}
      </section>
      {c.open.length > 0 && <section className="panel"><h2>Open now</h2><div className="scroll"><table className="fold three"><thead><tr><th>Stock</th><th>Opened</th><th className="n">Shares</th><th className="n">In</th><th className="n">Now</th><th className="n">Leaves at</th><th className="n">After costs</th><th>Why</th></tr></thead>
        <tbody>{c.open.map((x) => <tr key={x.symbol}><td><button className="link" onClick={() => pick(x.symbol)}>{x.symbol}</button>{x.side === "short" && " short"}</td><td data-k="Opened" title={`${il(x.entry_ts)} Israel`}>{ny(x.entry_ts, false)}</td><td className="n" data-k="Shares">{num(x.qty)}</td><td className="n" data-k="In">{price(x.entry_price)}</td><td className="n" data-k="Now">{price(x.price)}</td>
          <td className="n" data-k="Leaves at">{price(x.stop)}</td><td className={`n strong corner ${tone(x.pnl)}`}>{signed(x.pnl)}</td><td className="wide rest small muted" data-k="Why">It {x.reason}</td></tr>)}</tbody></table></div></section>}
      {c.charts.length > 0 && <section className="panel"><details><summary>All {c.charts.length} charts</summary><div className="scroll"><table className="fold three"><thead><tr><th>Market</th><th className="n">Price</th><th className="n">Today</th><th>Points</th><th className="n">Balance point</th><th className="n">Support</th><th className="n">Resistance</th></tr></thead>
        <tbody>{c.charts.map((x) => <tr key={x.market}><td><button className="link" onClick={() => pick(x.market)}>{x.market}</button></td><td className="n" data-k="Price">{price(x.price)}</td><td className={`n ${tone(x.change_pct ?? 0)}`} data-k="Today">{x.change_pct === null ? "–" : signedPct(x.change_pct)}</td><td className="corner">{x.points > 0 ? "Up" : x.points < 0 ? "Down" : "Mixed"}</td>
          <td className="n" data-k="Balance point">{price(x.balance)}</td><td className="n" data-k="Support">{x.below === null ? "–" : price(x.below)}</td><td className="n" data-k="Resistance">{x.above === null ? "–" : price(x.above)}</td></tr>)}</tbody></table></div></details></section>}
      {asking && <MoneyDialog title="Pretend money for chart reading" path={`/charts/money?style=${style}`} about="Chart reading starts again with this amount from the next whole day on, and the numbers count from there. What it holds now is let go without a result. Older trades stay in the log." money={c.began} onClose={() => setAsking(false)} done={reload} />}
    </>
  );
}

/** How many charts point the same way, which decides whether it trades at all. */
function Agreement({ c, needs }: { c: ChartsNow; needs: number }) {
  const up = c.charts.filter((x) => x.points > 0).length, down = c.charts.filter((x) => x.points < 0).length, a = c.agree ?? 0, strong = Math.abs(a) >= needs;
  const state = !c.today ? "Waits for the open" : c.over ? "Done for today" : c.open.length ? count(c.open.length, "open trade") : c.minutes < c.first ? "Reads the first hour" : strong ? "Looks for a trade" : "Waits";
  return (
    <section className="panel play" aria-label="Agreement of the charts">
      <div className="panel-head"><h2>Do the charts agree? <Info label="Why the charts must agree"><p>On ten years of prices, trading every support, resistance or shape that was broken lost money. It only paid when nearly all charts pointed the same way at that moment.</p><p>A chart points up while its price is above both today’s balance point and yesterday’s close, and down while it is below both.</p></Info></h2><span className={`tag ${c.open.length ? "good" : ""}`}>{state}</span></div>
      <div className="agree" role="img" aria-label={`${up} charts point up, ${down} point down`}><i style={{ left: `${(1 - needs) * 50}%` }} /><i style={{ left: `${(1 + needs) * 50}%` }} />{c.today && <b style={{ left: `${(1 + a) * 50}%` }} />}</div>
      <div className="agree-l small muted"><span>All down</span><span>Mixed</span><span>All up</span></div>
      <p>{c.today ? `${up} of ${c.charts.length} charts point up, ${down} down. That is ${pct(Math.abs(a) * 100, 0)} ${a < 0 ? "down" : "up"} on balance.` : "The first prices of the day are not here yet."} It trades beyond the marks at {pct(needs * 100, 0)}, from {c.first} minutes after the open, when a price breaks through support, resistance or a shape. On some days that never happens.</p>
    </section>
  );
}

/** What a five-minute trade needs, and how many there were today. */
function Breaks({ c }: { c: ChartsNow }) {
  const state = !c.today ? "Waits for the open" : c.over ? "Done for today" : c.open.length ? count(c.open.length, "open trade") : "Looks for a break";
  return (
    <section className="panel play" aria-label="Trades of today">
      <div className="panel-head"><h2>Trades of today</h2><span className={`tag ${c.open.length ? "good" : ""}`}>{state}</span></div>
      <div><b className="play-money">{num((c.finished ?? 0) + c.open.length)}</b><br /><span className="small muted">{c.open.length ? `${num(c.finished ?? 0)} of them are over` : "All of them are over"}</span></div>
      <p>It trades {c.trades?.length ? (c.trades.length > 3 ? `the ${c.trades.length} charts that cost least to trade` : c.trades.join(" and ")) : `all ${c.markets.length} charts`}, from {c.first} minutes after the open, when a price breaks through support, resistance or a shape{c.rush ? ` in a minute with at least ${c.rush} times the usual volume` : ""}. It leaves after {c.hold} minutes, or at once when the price goes back through the level.</p>
    </section>
  );
}
