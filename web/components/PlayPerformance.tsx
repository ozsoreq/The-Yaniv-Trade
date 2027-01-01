"use client";

import { useMemo, useState, type ReactNode } from "react";
import { cents, count, day, dayMonth, num, ny, nyDay, il, pct, price, signed, signedPct, tone, usd } from "@/lib/format";
import { PART, nameOfBrain, nameOfPart, partsOf, worthOf, type Brain, type Other, type Part, type PlayResults, type PlayStats } from "@/lib/plays";
import type { Trade } from "@/lib/types";
import { DayBars, HBars } from "./charts";
import { FigureRow, Figures, Icon, Seg } from "./ui";
import { WorthCurve } from "./WorthCurve";

type Look = "worth" | "drop" | "days" | "years";
type Dim = "strategy" | "stock" | "side" | "exit" | "reason";
const FEW_DAYS = 70; // more bars than this are too thin to read
const ROWS = 250;
const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const nameOf = (dim: Dim, key: string) => (dim === "strategy" ? PART[key] ?? key : dim === "side" ? (key === "long" ? "Bought" : "Sold short") : dim === "exit" || dim === "reason" ? cap(key) : key);

/** How the model with its strategies did, or the chart reader: the same panel in Mock and in a test of past days. */
export function PlayPerformance({ r, brain, others = [], tools, empty, note, open = null }: { r: PlayResults | null; brain: Brain; /** What the other ways of deciding made in the same time. */ others?: Other[]; tools?: ReactNode; empty: string; note?: ReactNode; /** Profit of what is held right now. */ open?: number | null }) {
  const [picked, setPart] = useState<Part>("both");
  const model = brain === "model", parts = partsOf(r, brain), part: Part = parts.includes(picked) ? picked : "both";
  const [look, setLook] = useState<Look>("worth");
  const [dim, setDim] = useState<Dim>("stock");
  const [table, setTable] = useState(false);
  const points = useMemo(() => (r ? worthOf(r, part) : []), [r, part]);
  const s = r?.[part] ?? null;
  const days = useMemo(() => points.map((p, i) => ({ day: p.date, net: p.worth - (i ? points[i - 1].worth : s?.start_money ?? 0) })), [points, s]);
  const years = Object.entries(s?.years ?? {});
  const looks: [Look, string][] = [["worth", "Balance"], ["drop", "Drop from peak"], ...(days.length > 1 && days.length <= FEW_DAYS ? [["days", "By day"] as [Look, string]] : []), ...(years.length > 1 ? [["years", "By year"] as [Look, string]] : [])];
  const shown = looks.some(([k]) => k === look) ? look : "worth";
  const by: Dim = (dim === "strategy" && (part !== "both" || !parts.length)) || (dim === "reason" && (brain !== "charts" || part === "night")) ? "stock" : dim;
  const groups = s?.by[by] ?? [];
  return (
    <section className="panel perf" aria-label="Performance">
      <div className="panel-head"><h2>Performance</h2>{tools}</div>
      {parts.length > 0 && <Seg label="Strategy" value={part} onChange={setPart} options={[["both", "Both together"], ...parts.map((p) => [p, nameOfPart(p)] as [Part, string])]} />}
      <div className="perf-head"><Headline s={s} open={part === "both" ? open : null} alone={part !== "both"} />{!s?.count && <p className="perf-empty"><Icon name="chart" size={20} />{empty}</p>}</div>
      {r && s && s.count > 0 && <>
        <p className="verdict"><Icon name="info" size={15} /><span>{verdict(s)}</span></p>
        <div className="perf-body">
          <div className="perf-chart">
            <div className="row between"><Seg label="Chart" value={shown} onChange={setLook} options={looks} /><button className="link small" aria-pressed={table} onClick={() => setTable(!table)}>{table ? "Show as a chart" : "Show as a table"}</button></div>
            {shown === "years" ? <Years r={r} part={part} table={table} /> : table ? <DayTable points={points} days={days} /> : shown === "days" ? <DayBars days={days} /> : <WorthCurve points={points} start={s.start_money} look={shown} />}
          </div>
          <div className="perf-side">
            <h3>Profit after costs by {by === "exit" ? "reason for closing" : by === "reason" ? "what it saw" : by}</h3>
            <Seg label="Group by" value={by} onChange={setDim} options={[["stock", "Stock"], ...(brain === "charts" && part !== "night" ? [["reason", "What it saw"] as [Dim, string]] : []), ...(parts.length && part === "both" ? [["strategy", "Strategy"] as [Dim, string]] : []), ["side", "Side"], ["exit", "Exit"]]} />
            <HBars rows={groups.map((g) => ({ key: g.key, label: nameOf(by, g.key), value: g.net, tip: `${count(g.trades, "trade")}, ${pct((g.wins / g.trades) * 100, 0)} won, ${usd(g.cost)} in costs` }))} format={(v) => signed(v, Math.abs(v) >= 10_000 ? 0 : 2)} />
            {by === "stock" && s.by.stock.length >= 24 && <p className="tiny">The 12 best and the 12 worst stocks.</p>}
            <dl className="facts">
              <Fact k="Best trade" v={s.best && s.best.net > 0 ? `${s.best.symbol} ${signed(s.best.net)}` : "None won"} />
              <Fact k="Worst trade" v={s.worst && s.worst.net < 0 ? `${s.worst.symbol} ${signed(s.worst.net)}` : "None lost"} />
              <Fact k="Average trade" v={signed(s.net / s.count, 3)} />
              <Fact k="Trades a day" v={num(s.count / Math.max(1, s.days), 1)} />
              <Fact k="Days with a profit" v={`${num(s.good_days)} of ${num(s.days)}`} />
              <Fact k="Most losses in a row" v={num(s.streak)} />
              <Fact k="Before costs" v={signed(s.gross, cents(s.gross))} />
            </dl>
          </div>
        </div>
        <Compare r={r} brain={brain} others={others} />
      </>}
      {note && <p className="tiny">{note}</p>}
    </section>
  );
}

const Fact = ({ k, v }: { k: string; v: string }) => <div><dt>{k}</dt><dd>{v}</dd></div>;

/** What these numbers prove. One night is one try, however many stocks it holds, because they mostly move together. */
function verdict(s: PlayStats) {
  if (s.days < 60) return `${count(s.days, "day")} ${s.days === 1 ? "is" : "are"} far too few to tell skill from luck, good or bad. All trades of one day are more or less one bet. It takes a year or more.`;
  if (s.days < 250) return "Less than a year is still mostly luck. Look at several years before you trust it.";
  return "Past years are no promise. Expect clearly less than this from now on, and years that lose.";
}

/** Always complete, so that you can see what will be measured. */
function Headline({ s, open, alone }: { s: PlayStats | null; open: number | null; /** One strategy, which shares the money with the other. */ alone: boolean }) {
  const none = !s?.count, change = s ? s.end_money - s.start_money : 0;
  return (
    <>
      <Figures main={{ label: "Profit after costs", value: signed(s?.net ?? 0, cents(s?.net ?? 0)), tone: tone(s?.net ?? 0), note: <>{s && !none ? <>{signedPct((change / s.start_money) * 100)}{s.year_pct !== null && `, or ${signedPct(s.year_pct, 1)} a year`}</> : "Nothing sold yet"}{open !== null && <>. Open now <span className={tone(open)}>{signed(open)}</span></>}</> }}
        rest={[
          { label: "Starting balance", value: s ? usd(s.start_money, cents(s.start_money)) : "–", note: alone ? "Shared by both strategies" : "At the start of what is shown" },
          { label: alone ? "With its profits alone" : "Balance at the end", value: s ? usd(s.end_money, cents(s.end_money)) : "–", note: s ? <span className={tone(change)}>{signed(change, cents(change))}</span> : "" },
          { label: "Finished trades", value: num(s?.count ?? 0), note: none ? "None yet" : `${num(s!.won)} won, ${num(s!.lost)} lost` },
        ]} />
      <FigureRow figures={[
        { label: "Win rate", value: none || s!.win_rate === null ? "–" : pct(s!.win_rate * 100, 0), note: "Trades with a profit" },
        { label: "Profit factor", value: s?.factor ? num(s.factor, 2) : "–", note: s?.factor ? `Won ${usd(s.factor)} for each $1 lost` : "Won for each $1 lost" },
        { label: "Average win", value: s?.avg_win ? signed(s.avg_win) : "–", note: s?.avg_loss ? `Average loss ${signed(s.avg_loss)}` : "Average loss –" },
        { label: "Largest drop", value: none ? "–" : pct(s!.drop_pct, s!.drop_pct < 1 ? 2 : 1), note: none ? "From the highest point" : `${usd(s!.drop, cents(s!.drop))} from the highest point` },
        { label: "Costs", value: usd(s?.cost ?? 0, cents(s?.cost ?? 0)), note: none ? "Fees and price gaps" : `${usd(s!.cost / s!.count, 3)} per trade` },
      ]} />
    </>
  );
}

/** Beside the other ways of deciding, and an index fund, which is what doing nothing would have earned. */
function Compare({ r, brain, others }: { r: PlayResults; brain: Brain; others: Other[] }) {
  const total = (s: PlayStats) => (s.end_money / s.start_money - 1) * 100;
  const row = (name: string, s: PlayStats) => ({ name, net: total(s), year: s.year_pct, drop: s.drop_pct, trades: s.count as number | null, cost: s.cost as number | null });
  const rows = [...partsOf(r, brain).map((p) => row(nameOfPart(p), r[p]!)), row(nameOfBrain(brain, !!r.night), r.both),
    ...others.filter((o) => o.s.days).map((o) => row(o.name, o.s)),
    ...(r.fund ? [{ name: "S&P 500 index fund, bought once and kept", net: r.fund.net_pct, year: r.fund.year_pct, drop: r.fund.drop_pct, trades: null, cost: null }] : [])];
  return <div className="scroll"><table className="fold three"><thead><tr><th>Side by side</th><th className="n">Result</th><th className="n">A year</th><th className="n">Largest drop</th><th className="n">Trades</th><th className="n">Costs</th></tr></thead>
    <tbody>{rows.map((x) => <tr key={x.name}><td>{x.name}</td><td className={`n strong ${tone(x.net)}`} data-k="Result">{signedPct(x.net, 1)}</td><td className="n" data-k="A year">{x.year === null ? "–" : signedPct(x.year, 1)}</td><td className="n" data-k="Largest drop">{pct(x.drop, x.drop < 1 ? 2 : 1)}</td>
      <td className="n" data-k="Trades">{x.trades === null ? "–" : num(x.trades)}</td><td className="n" data-k="Costs">{x.cost === null ? "–" : usd(x.cost, 0)}</td></tr>)}</tbody></table></div>;
}

function Years({ r, part, table }: { r: PlayResults; part: Part; table: boolean }) {
  const rows = Object.entries(r[part]?.years ?? {}), parts = (["night", "day", "charts", "live", "both"] as const).filter((p) => r[p]);
  if (!table) return <HBars rows={rows.map(([y, v]) => ({ key: y, label: y, value: v, tip: `${signedPct(v, 1)} after costs in ${y}` }))} format={(v) => signedPct(v, 1)} />;
  return <div className="perf-table"><table><thead><tr><th>Year</th>{parts.map((p) => <th key={p} className="n">{parts.length > 1 ? PART[p] : "After costs"}</th>)}</tr></thead>
    <tbody>{[...rows].reverse().map(([y]) => <tr key={y}><td>{y}</td>{parts.map((p) => { const v = r[p]!.years[y]; return <td key={p} className={`n ${v === undefined ? "" : tone(v)}`}>{v === undefined ? "–" : signedPct(v, 1)}</td>; })}</tr>)}</tbody></table></div>;
}

function DayTable({ points, days }: { points: { date: string; worth: number; fund?: number }[]; days: { net: number }[] }) {
  const rows = points.map((p, i) => ({ ...p, net: days[i].net })).slice(-ROWS).reverse();
  return <div className="perf-table"><table><thead><tr><th>Day</th><th className="n">After costs</th><th className="n">Balance</th><th className="n">Index fund</th></tr></thead>
    <tbody>{rows.map((p) => <tr key={p.date}><td className="nowrap">{day(p.date)}</td><td className={`n ${tone(p.net)}`}>{signed(p.net)}</td><td className="n strong">{usd(p.worth, cents(p.worth))}</td><td className="n">{p.fund === undefined ? "–" : usd(p.fund, cents(p.fund))}</td></tr>)}</tbody></table>
    {points.length > ROWS && <p className="tiny">The newest {ROWS} of {num(points.length)} days. The log has all of them.</p>}</div>;
}

const when = (ts: number) => `${dayMonth(nyDay(ts))}, ${ny(ts, false)}`;

export function PlayTrades({ trades, total }: { trades: Trade[]; total: number }) {
  const [all, setAll] = useState(false);
  if (!trades.length) return null;
  const rows = all ? trades : trades.slice(0, 40), charts = trades.every((t) => t.setup !== "night" && t.setup !== "day");
  return (
    <section className="panel"><h2>Trades</h2>
      {total > trades.length && <p className="muted">The newest {num(trades.length)} of {num(total)} trades. The log has all of them.</p>}
      <div className="scroll"><table className="fold three">
        <thead><tr><th>Opened</th><th>Stock</th><th>{charts ? "Side" : "Strategy"}</th><th className="n">Shares</th><th className="n">In</th><th className="n">Out</th><th>Closed</th><th className="n">Costs</th><th className="n">After costs</th><th>Why</th></tr></thead>
        <tbody>{rows.map((t) => <tr key={t.id}>
          <td className="nowrap" title={`${il(t.entry_ts)} Israel`}>{when(t.entry_ts)}</td><td className="strong" data-k="Stock">{t.symbol}</td><td className="nowrap" data-k={charts ? "Side" : "Strategy"}>{charts ? (t.side === "short" ? "Short" : "Bought") : <>{t.setup === "night" ? "Night" : t.setup === "day" ? "Day" : t.setup === "live" ? "Live" : PART[t.setup] ? "Chart" : t.setup}{t.side === "short" && ", short"}</>}</td>
          <td className="n" data-k="Shares">{num(t.qty)}</td><td className="n" data-k="In">{price(t.entry_price)}</td><td className="n" data-k="Out">{price(t.exit_price)}</td><td className="nowrap" data-k="Closed" title={`${il(t.exit_ts)} Israel`}>{when(t.exit_ts)}</td>
          <td className="n" data-k="Costs">{usd(t.cost)}</td><td className={`n strong corner ${tone(t.net)}`}>{signed(t.net)}</td><td className="wide rest small muted" data-k="Why">{cap(t.reason)}. {t.exit_text}.</td></tr>)}</tbody></table></div>
      {!all && trades.length > rows.length && <button className="link" onClick={() => setAll(true)}>Show {num(trades.length)} trades</button>}
      <p className="tiny">Times are New York time. Israel is seven hours ahead for most of the year.</p>
    </section>
  );
}
