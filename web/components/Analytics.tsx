"use client";

import { useMemo, useState, type ReactNode } from "react";
import { analyse, groupBy, type Analysis, type Dim } from "@/lib/analytics";
import { SETUPS, count, day, dayMonth, duration, num, ny, nyDay, pct, signed, signedPct, tone, usd } from "@/lib/format";
import type { Trade } from "@/lib/types";
import { DayBars, HBars } from "./charts";
import { ProfitCurve } from "./ProfitCurve";
import { FigureRow, Figures, Icon, Seg } from "./ui";

type Look = "profit" | "drop" | "days";
const DIMS: [Dim, string][] = [["stock", "Stock"], ["setup", "Setup"], ["exit", "Exit"], ["side", "Side"], ["hour", "Hour"], ["why", "Why"]];
const BY: Partial<Record<Dim, string>> = { exit: "reason for closing", why: "reason for buying" };
const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const label = (dim: Dim, key: string) => (dim === "setup" ? SETUPS[key] ?? key : dim === "side" ? (key === "long" ? "Bought" : "Sold short") : cap(key));

/** How a set of trades performed: the same panel for a running test, a finished one, and the mock or live session. */
export function Analytics({ trades, startMoney, balance, open = null, tools, note, weights, empty = "The numbers fill in with the first finished trade." }: {
  trades: Trade[]; startMoney: number | null; /** What the account is worth now. Worked out from the trades if it is not given. */ balance?: number | null; open?: number | null; tools?: ReactNode; note?: ReactNode; empty?: string; weights?: string;
}) {
  const a = useMemo(() => analyse(trades), [trades]);
  const [look, setLook] = useState<Look>("profit");
  const [dim, setDim] = useState<Dim>("stock");
  const [table, setTable] = useState(false);
  const groups = useMemo(() => groupBy(trades, dim), [trades, dim]);
  const several = a.days.length > 1;
  const shown = look === "days" && !several ? "profit" : look;
  return (
    <section className="panel perf" aria-label="Performance">
      <div className="panel-head"><h2>Performance</h2>{tools}</div>
      <div className="perf-head"><Headline a={a} startMoney={startMoney} balance={balance !== undefined ? balance : startMoney === null ? null : startMoney + a.net + (open ?? 0)} open={open} />{!a.count && <p className="perf-empty"><Icon name="chart" size={20} />{empty}</p>}</div>
      {a.count > 0 && weights && <p className="verdict"><Icon name="info" size={15} /><span>{verdict(a, weights)}</span></p>}
      {a.count > 0 && (
        <div className="perf-body">
          <div className="perf-chart">
            <div className="row between">
              <Seg label="Chart" value={shown} onChange={setLook} options={[["profit", "Profit"], ["drop", "Drop from peak"], ...(several ? [["days", "By day"] as [Look, string]] : [])]} />
              <button className="link small" aria-pressed={table} onClick={() => setTable(!table)}>{table ? "Show as a chart" : "Show as a table"}</button>
            </div>
            {table ? <PointTable a={a} look={shown} /> : shown === "days" ? <DayBars days={a.days} /> : <ProfitCurve points={a.points} look={shown} oneDay={!several} />}
          </div>
          <div className="perf-side">
            <h3>Profit after costs by {BY[dim] ?? dim}</h3>
            <Seg label="Group by" value={dim} onChange={setDim} options={trades.some((t) => t.pace) ? DIMS : DIMS.filter(([d]) => d !== "why")} />
            <HBars rows={groups.map((g) => ({ key: g.key, label: label(dim, g.key), value: g.net, tip: `${count(g.trades, "trade")}, ${pct((g.wins / g.trades) * 100, 0)} won, ${usd(g.cost)} in costs` }))} />
            {dim === "hour" && <p className="tiny">The hour each trade was opened, New York time.</p>}
            {dim === "why" && <p className="tiny">Filler trades are made when too long passes without a good signal, so that the day reaches its number of trades.</p>}
            <dl className="facts">
              <Fact k="Best trade" v={a.best && a.best.net > 0 ? `${a.best.symbol} ${signed(a.best.net)}` : "None won"} />
              <Fact k="Worst trade" v={a.worst && a.worst.net < 0 ? `${a.worst.symbol} ${signed(a.worst.net)}` : "None lost"} />
              <Fact k="Average trade" v={signed(a.perTrade!, 3)} />
              <Fact k="Average time held" v={duration(a.held!)} />
              <Fact k="Most losses in a row" v={num(a.worstStreak)} />
              <Fact k="Before costs" v={signed(a.gross)} />
            </dl>
          </div>
        </div>
      )}
      {note && <p className="tiny">{note}</p>}
    </section>
  );
}

const PROOF_TRADES = 500; // what gate 2 asks for
/** What these numbers prove, which is little for a long time. */
function verdict(a: Analysis, weights: string) {
  const guess = weights === "starting" ? "The strategy is still a guess: its signal weights were set by hand, not learned from real prices. " : "";
  return a.count < PROOF_TRADES ? `${guess}${count(a.count, "trade")} in ${count(a.days.length, "day")} ${a.count === 1 ? "is" : "are"} too few to tell skill from luck, good or bad.`
    : `${guess}Even ${num(a.count)} trades on days you have looked at prove little. Gate 2 tests on days nobody has seen.`;
}

const Fact = ({ k, v }: { k: string; v: string }) => <div><dt>{k}</dt><dd>{v}</dd></div>;

/** Always complete, so that you can see what will be measured. What needs a finished trade shows a dash until then. */
function Headline({ a, startMoney, balance, open }: { a: Analysis; startMoney: number | null; balance: number | null; open: number | null }) {
  const none = !a.count;
  const change = startMoney && balance !== null ? balance - startMoney : null;
  return (
    <>
      <Figures main={{ label: "Profit after costs", value: signed(a.net), tone: tone(a.net), note: <>{startMoney && !none ? `${signedPct((a.net / startMoney) * 100)} of the account` : "Nothing sold yet"}{open !== null && <>. Open now <span className={tone(open)}>{signed(open)}</span></>}</> }}
        rest={[
          { label: "Starting balance", value: startMoney ? usd(startMoney) : "–", note: "At the start of what is shown" },
          { label: "Current balance", value: balance !== null ? usd(balance) : "–", note: change === null ? "" : <><span className={tone(change)}>{signed(change)}</span>{open !== null && " with open trades"}</> },
          { label: "Finished trades", value: num(a.count), note: none ? "None yet" : `${num(a.won)} won, ${num(a.lost)} lost` },
        ]} />
      <FigureRow figures={[
        { label: "Win rate", value: none ? "–" : pct(a.winRate! * 100, 0), note: "Trades with a profit" },
        { label: "Profit factor", value: a.factor === null ? "–" : num(a.factor, 2), note: none ? "Won for each $1 lost" : a.factor === null ? "Nothing lost yet" : `Won ${usd(a.factor)} for each $1 lost` },
        { label: "Average win", value: a.avgWin === null ? "–" : signed(a.avgWin), note: a.avgLoss === null ? "Average loss –" : `Average loss ${signed(a.avgLoss)}` },
        { label: "Largest drop", value: none ? "–" : usd(a.drop), note: startMoney && !none ? `${pct((a.drop / startMoney) * 100, 2)} of the account` : "From the highest point" },
        { label: "Costs", value: usd(a.cost), note: none ? "Fees and price gaps" : `${usd(a.cost / a.count, 3)} per trade` },
      ]} />
    </>
  );
}

const ROWS = 200;
function PointTable({ a, look }: { a: Analysis; look: Look }) {
  if (look === "days") return <div className="perf-table"><table><thead><tr><th>Day</th><th className="n">Trades</th><th className="n">Costs</th><th className="n">After costs</th></tr></thead>
    <tbody>{[...a.days].reverse().map((d) => <tr key={d.day}><td className="nowrap">{day(d.day, false)}</td><td className="n">{d.trades}</td><td className="n">{usd(d.cost)}</td><td className={`n strong ${tone(d.net)}`}>{signed(d.net)}</td></tr>)}</tbody></table></div>;
  const rows = a.points.filter((p) => p.trade).slice(-ROWS).reverse();
  return <div className="perf-table"><table><thead><tr><th>Closed</th><th>Stock</th><th className="n">This trade</th><th className="n">Profit so far</th><th className="n">Below peak</th></tr></thead>
    <tbody>{rows.map((p) => <tr key={p.trade!.id}><td className="nowrap">{a.days.length > 1 && `${dayMonth(nyDay(p.ts))}, `}{ny(p.ts)}</td><td>{p.trade!.symbol}</td><td className={`n ${tone(p.trade!.net)}`}>{signed(p.trade!.net)}</td><td className="n strong">{signed(p.net)}</td><td className="n">{usd(Math.abs(p.drop))}</td></tr>)}</tbody></table>
    {a.count > ROWS && <p className="tiny">The newest {ROWS} of {num(a.count)} trades.</p>}</div>;
}
