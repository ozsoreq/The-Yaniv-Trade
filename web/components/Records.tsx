"use client";

import { Fragment, useState } from "react";
import { api } from "@/lib/api";
import { count, day, dayMonth, il, ny, nyDay, num, price, signed, signedPct, tone, usd } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import { brainOf, type DayDetails, type DayRecord, type DaySum, type Plays, type Pot, type Records as All } from "@/lib/plays";
import { Failed, Info, Notice } from "./ui";

const FEW = 20; // days that are listed at first
const EMPTY: DaySum = { trades: 0, won: 0, bought: 0, gross: 0, cost: 0, net: 0 };
const add = (rows: (DaySum | null)[]) => rows.reduce<DaySum>((a, x) => (x ? { trades: a.trades + x.trades, won: a.won + x.won, bought: a.bought + x.bought, gross: a.gross + x.gross, cost: a.cost + x.cost, net: a.net + x.net } : a), EMPTY);

/** Everything that Mock saved, as a pivot table: a row for each day, and in it every single trade. */
export function Records() {
  const { data: r, error } = useData<All>("/mock/days", 60_000);
  const { data: p } = useData<Plays>("/plays", 60_000);
  const [picked, pick] = useState<Pot | "all" | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [whole, setWhole] = useState(false);
  const file = useAction();
  if (!r) return error === "Not Found" ? <Notice>A table with everything that was recorded on each day comes here. The engine does not send it yet: in Fly, open the app and choose “Deploy now”.</Notice> : <Failed text={error} />;
  const brain = brainOf(p), first = r.pots.some((x) => x.key === brain) ? brain : r.pots[0]?.key, show = picked ?? first ?? "all";
  const dates = [...new Set(r.days.filter((d) => show === "all" || d.pot === show).map((d) => d.date))];
  const listed = whole ? dates : dates.slice(0, FEW);
  return (
    <section className="panel records" aria-label="Records of every day">
      <div className="panel-head"><h2>Records of every day <Info label="How to read this table"><p>Each row is one day in New York. Press a day to see every trade of it, with its prices, times, costs and reason, and what the engine said.</p><p>“Money traded” adds up everything that was bought and everything that was sold. The same dollars are used several times, one trade after another, so it can be far more than there is. “Total invested” counts only what was bought.</p><p>“Total balance” is all the money there is at the end of the day, with every profit and loss so far. No trade ever uses more than that.</p><p>“Nasdaq” is how much QQQ, the fund with the 100 largest companies of the Nasdaq, moved from the close before to the close of that day.</p><p>A night belongs to the day on which it is sold. A star marks days before the pretend money was set again. They stay here, but no longer count in the results.</p></Info></h2>
        <button className="btn small" disabled={file.busy} title="Every trade of all days and all choices, to open in Excel" onClick={() => void file.run(() => api.download("/mock/trades.csv", `mock-trades-${nyDay(Date.now() / 1000)}.csv`))}>{file.busy ? "Preparing…" : "Download for Excel"}</button></div>
      <Failed text={file.error || error} />
      {!r.days.length ? <p className="empty">Nothing is recorded yet. The first day appears here with its first trade.</p> : <>
        <label className="field inline"><span>Show</span><select aria-label="Whose records" value={show} onChange={(e) => { pick(e.target.value as Pot | "all"); setOpen(null); }}>{r.pots.map((x) => <option key={x.key} value={x.key}>{x.name}</option>)}{r.pots.length > 1 && <option value="all">All of them, side by side</option>}</select></label>
        <div className="scroll">{show === "all" ? <SideBySide r={r} dates={listed} go={(pot, date) => { pick(pot); setOpen(date); }} /> : <One key={show} pot={show} rows={r.days.filter((d) => d.pot === show)} dates={listed} open={open} setOpen={setOpen} />}</div>
        {dates.length > listed.length && <button className="link" onClick={() => setWhole(true)}>Show all {num(dates.length)} days</button>}
      </>}
    </section>
  );
}

const Star = ({ d }: { d: DayRecord }) => (d.counts ? null : <span title="Before the pretend money was set again"> *<span className="sr"> before the pretend money was set again</span></span>);
const Net = ({ v }: { v: DaySum | null }) => (v?.trades ? <span className={tone(v.net)}>{signed(v.net)}</span> : <span className="muted">–</span>);

const Move = ({ v }: { v?: number | null }) => (v == null ? <span className="muted">–</span> : <span className={tone(v)}>{signedPct(v)}</span>);
const paid = (d: DayRecord) => d.invested ?? d.all.bought;
/** Everything bought and sold. An older engine does not say what was sold. */
const traded = (rows: DayRecord[]) => (rows.some((d) => d.traded === undefined) ? "–" : usd(rows.reduce((a, d) => a + d.traded!, 0), 0));
/** What the days made of the Nasdaq together. A day counts once, whoever traded on it. Nothing if a finished day is missing. */
const together = (rows: DayRecord[]) => {
  if (rows.some((d) => d.over && d.nasdaq == null)) return null;
  const days = [...new Map(rows.filter((d) => d.nasdaq != null).map((d) => [d.date, d.nasdaq!])).values()];
  return days.length ? (days.reduce((a, x) => a * (1 + x / 100), 1) - 1) * 100 : null;
};

/** One way of deciding: the night, the day, and both. */
function One({ pot, rows, dates, open, setOpen }: { pot: Pot; rows: DayRecord[]; dates: string[]; open: string | null; setOpen: (d: string | null) => void }) {
  const of = Object.fromEntries(rows.map((d) => [d.date, d])), nights = pot !== "older", shown = rows.filter((d) => d.counts), last = shown.reduce<DayRecord | null>((a, d) => (a && a.date > d.date ? a : d), null);
  const sums = [nights ? add(shown.map((d) => d.night)) : null, add(shown.map((d) => d.day)), add(shown.map((d) => d.all))], wide = nights ? 14 : 10;
  const cells = (night: DaySum | null, byDay: DaySum | null, all: DaySum, invested: number) => <>
    {nights && <><td className="n first">{night ? num(night.trades) : "–"}</td><td className="n"><Net v={night} /></td><td className="n first">{byDay ? num(byDay.trades) : "–"}</td><td className="n"><Net v={byDay} /></td></>}
    <td className="n first">{num(all.trades)}</td><td className="n">{num(all.won)}</td><td className="n">{usd(invested, 0)}</td><td className="n">{signed(all.gross)}</td><td className="n">{usd(all.cost)}</td><td className="n strong"><Net v={all} /></td></>;
  return (
    <table className="pivot">
      <thead>
        {nights && <tr><th rowSpan={2}>Day</th><th rowSpan={2} className="n first">Nasdaq</th><th rowSpan={2} className="n first">Money traded</th><th rowSpan={2} className="n">Total balance</th><th colSpan={2} className="first">Night strategy</th><th colSpan={2} className="first">{pot === "model" ? "Day strategy" : pot === "live" ? "Live model by day" : "Chart reading by day"}</th><th colSpan={6} className="first">Both together</th></tr>}
        <tr>{!nights && <><th>Day</th><th className="n first">Nasdaq</th><th className="n first">Money traded</th><th className="n">Total balance</th></>}{nights && <><th className="n first">Trades</th><th className="n">After costs</th><th className="n first">Trades</th><th className="n">After costs</th></>}
          <th className="n first">Trades</th><th className="n">Won</th><th className="n">Total invested</th><th className="n">Before costs</th><th className="n">Costs</th><th className="n">After costs</th></tr>
      </thead>
      <tbody>{dates.map((date) => { const d = of[date], on = open === date; return (
        <Fragment key={date}><tr>
          <td className="nowrap"><button className="link" aria-expanded={on} onClick={() => setOpen(on ? null : date)}><span aria-hidden>{on ? "▾" : "▸"}</span> {day(date)}</button><Star d={d} />{(d.held > 0 || (!d.over && date >= nyDay(Date.now() / 1000))) && <><br /><span className="small muted">{d.held ? `Holds ${count(d.held, "stock")}` : "Not finished"}</span></>}</td>
          <td className="n first"><Move v={d.nasdaq} />{d.nasdaq != null && date === nyDay(Date.now() / 1000) && !d.over && <><br /><span className="small muted">so far</span></>}</td>
          <td className="n first strong">{traded([d])}</td><td className="n strong">{d.balance === null ? "–" : usd(d.balance)}</td>
          {cells(d.night, d.day, d.all, paid(d))}</tr>
          {on && <tr className="inside"><td colSpan={wide}><Details pot={pot} date={date} /></td></tr>}</Fragment>); })}</tbody>
      <tfoot><tr><th scope="row">{shown.length === rows.length ? "All days" : "Days without *"}</th><td className="n first"><Move v={together(shown)} /></td><td className="n first">{traded(shown)}</td><td className="n">{last?.balance ? usd(last.balance) : ""}</td>{cells(sums[0], sums[1], sums[2]!, shown.reduce((a, d) => a + paid(d), 0))}</tr></tfoot>
    </table>
  );
}

/** All ways of deciding on the same days. */
function SideBySide({ r, dates, go }: { r: All; dates: string[]; go: (pot: Pot, date: string) => void }) {
  const of = Object.fromEntries(r.days.map((d) => [`${d.date} ${d.pot}`, d]));
  return (
    <table className="pivot">
      <thead><tr><th rowSpan={2}>Day</th><th rowSpan={2} className="n first">Nasdaq</th>{r.pots.map((x) => <th key={x.key} colSpan={4} className="first">{x.name}</th>)}</tr>
        <tr>{r.pots.map((x) => <Fragment key={x.key}><th className="n first">Trades</th><th className="n">Money traded</th><th className="n">After costs</th><th className="n">Total balance</th></Fragment>)}</tr></thead>
      <tbody>{dates.map((date) => <tr key={date}><td className="nowrap">{day(date)}</td><td className="n first"><Move v={r.days.find((d) => d.date === date)?.nasdaq} /></td>{r.pots.map((x) => { const d = of[`${date} ${x.key}`]; return (
        <Fragment key={x.key}><td className="n first">{d ? <><button className="link" title={`See every trade of ${x.name}`} onClick={() => go(x.key, date)}>{num(d.all.trades)}</button><Star d={d} />{d.held > 0 && <><br /><span className="small muted">Holds {num(d.held)}</span></>}</> : "–"}</td><td className="n">{d ? traded([d]) : "–"}</td><td className="n"><Net v={d?.all ?? null} /></td><td className="n">{d?.balance ? usd(d.balance) : "–"}</td></Fragment>); })}</tr>)}</tbody>
      <tfoot><tr><th scope="row">Days without *</th><td className="n first"><Move v={together(r.days.filter((d) => d.counts))} /></td>{r.pots.map((x) => { const mine = r.days.filter((d) => d.pot === x.key && d.counts), s = add(mine.map((d) => d.all)); return <Fragment key={x.key}><td className="n first">{num(s.trades)}</td><td className="n">{traded(mine)}</td><td className="n strong"><Net v={s} /></td><td /></Fragment>; })}</tr></tfoot>
    </table>
  );
}

/** Everything that was saved of one day. */
function Details({ pot, date }: { pot: Pot; date: string }) {
  const { data: d, error } = useData<DayDetails>(`/mock/days/${date}?pot=${pot}`, 60_000);
  if (!d) return error ? <Failed text={error} /> : <p className="muted">Loading…</p>;
  const at = (ts: number) => <span title={`${il(ts)} Israel`}>{nyDay(ts) === date ? "" : `${dayMonth(nyDay(ts))}, `}{ny(ts, false)}</span>;
  const how = (x: { part: string; side: string }) => `${x.part === "night" ? "Night" : "Day"}${x.side === "short" ? ", short" : ""}`;
  return (
    <div className="stack">
      {d.trades.length + d.held.length > 0 ? <table>
        <thead><tr><th>Stock</th><th>Strategy</th><th className="n">Shares</th><th>Opened</th><th className="n">In</th><th>Closed</th><th className="n">Out</th><th className="n">Before costs</th><th className="n">Costs</th><th className="n">After costs</th><th>Why</th></tr></thead>
        <tbody>
          {d.held.map((x) => <tr key={`${x.part}${x.symbol}${x.entry_ts}`}><td className="strong">{x.symbol}</td><td className="nowrap">{how(x)}</td><td className="n">{num(x.qty)}</td><td className="nowrap">{at(x.entry_ts)}</td><td className="n">{price(x.entry_price)}</td><td className="nowrap muted" colSpan={6}>Not sold yet</td></tr>)}
          {d.trades.map((x) => <tr key={x.id}><td className="strong">{x.symbol}</td><td className="nowrap">{how(x)}</td><td className="n">{num(x.qty)}</td><td className="nowrap">{at(x.entry_ts)}</td><td className="n">{price(x.entry_price)}</td><td className="nowrap">{at(x.exit_ts)}</td><td className="n">{price(x.exit_price)}</td>
            <td className="n">{signed(x.gross)}</td><td className="n" title={Object.entries(x.costs ?? {}).filter(([, v]) => v).map(([k, v]) => `${k} ${usd(v, 4)}`).join(", ")}>{usd(x.cost)}</td><td className={`n strong ${tone(x.net)}`}>{signed(x.net)}</td><td className="wide small muted">{x.reason[0]?.toUpperCase()}{x.reason.slice(1)}. {x.exit_text}.</td></tr>)}
        </tbody></table> : <p className="muted">No trades on this day.</p>}
      {d.said.length > 0 && <div><h3>What the engine said</h3><ul className="said">{d.said.map((s, i) => <li key={i}><span className="muted">{ny(s.ts, false)}</span> {s.text}</li>)}</ul></div>}
      <p className="tiny">Times are New York time.{!d.said.length && pot !== "older" && " What the engine said is kept from 31 December 2026 on."}</p>
    </div>
  );
}
