"use client";

import { useState } from "react";
import { TradeTable } from "@/components/Trades";
import { CostSplit, DayBars, HBars } from "@/components/charts";
import { useStatus } from "@/components/Shell";
import { Failed, Loading, Seg, Stat } from "@/components/ui";
import { api } from "@/lib/api";
import { SETUPS, count, day, hourInIsrael, num, nyDay, pct, signed, tone, usd } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import type { Mode, Results, Slice } from "@/lib/types";

const back = (days: number) => nyDay(Date.now() / 1000 - days * 86400);

export default function ResultsPage() {
  const { status } = useStatus();
  const [picked, pick] = useState<Mode | null>(null);
  const [range, setRange] = useState("90");
  const [dim, setDim] = useState<"stock" | "setup" | "hour">("stock");
  const [table, setTable] = useState(false);
  const mode = picked ?? status?.mode ?? null;
  const start = range === "all" ? "" : `&start=${back(Number(range))}`;
  const { data: r, error } = useData<Results>(mode && `/results?mode=${mode}${start}`, 60_000);
  const { run, error: exportError, busy } = useAction();
  const days = r?.days.length ? r.days.map((d) => d.day) : [nyDay(Date.now() / 1000)];
  const name = (s: Slice) => (dim === "setup" ? SETUPS[s.key] ?? s.key : s.key);
  return (
    <>
      <div className="head"><div><h1>Results</h1><p className="muted">Everything here is after costs. Test runs never appear on this screen.</p></div>
        <div className="row"><Seg label="Mode" value={mode ?? "paper"} onChange={pick} options={[["paper", "Paper"], ["live", "Live"]]} />
          <Seg label="Period" value={range} onChange={setRange} options={[["30", "30 days"], ["90", "90 days"], ["all", "All"]]} />
          <button className="btn" disabled={busy || !r?.count} onClick={() => void run(() => api.download(`/results/export.csv?mode=${mode}${start}`, `trades-${mode}.csv`))}>Export with shekels</button></div></div>
      <Failed text={exportError} />
      {!r ? <Loading error={error} /> : !r.days.length && !r.count ? (
        <section className="panel"><div className="empty"><h2>No {mode} results yet</h2><p>{mode === "live" ? "Live results start once real money is unlocked. That takes gates 1 to 4." : "Paper results appear after the first trading day on live prices. To see trades now, replay a past day on the Test screen."}</p></div></section>
      ) : <>
        <section className="panel"><dl className="stats">
          <Stat label="Profit after costs" value={signed(r.net)} tone={tone(r.net)} note={`${signed(r.gross)} before costs`} />
          <Stat label="Went to costs" value={usd(r.cost)} note={r.count ? `${usd(r.cost / r.count, 3)} per trade` : undefined} />
          <Stat label="Trades" value={num(r.count)} note={r.days.length ? count(r.days.length, "full trading day") : "Today is not over yet"} />
          <Stat label="Won" value={r.win_rate === null ? "–" : pct(r.win_rate * 100, 0)} />
          <Stat label="Largest drop in a day" value={usd(r.largest_drop)} />
          <Stat label="Running cost" value={`${usd(r.running_monthly)} a month`} note="Server, data and storage. Not included above" />
        </dl></section>
        {r.days.length > 0 && <section className="panel"><div className="panel-head"><h2>By day</h2><button className="link small" onClick={() => setTable(!table)}>{table ? "Show as a chart" : "Show as a table"}</button></div>
          {table ? <div className="scroll"><table><thead><tr><th>Day</th><th className="n">Trades</th><th className="n">Won</th><th className="n">Costs</th><th className="n">Largest drop</th><th className="n">After costs</th><th className="n">Settings</th></tr></thead>
            <tbody>{[...r.days].reverse().map((d) => <tr key={d.day}><td>{day(d.day)}</td><td className="n">{d.trades}</td><td className="n">{d.wins}</td><td className="n">{usd(d.cost)}</td><td className="n">{usd(d.largest_drop ?? 0)}</td><td className={`n strong ${tone(d.net)}`}>{signed(d.net)}</td><td className="n">v{d.settings_version}</td></tr>)}</tbody></table></div>
            : <DayBars days={r.days} />}</section>}
        <div className="cols">
          <section className="panel"><div className="panel-head"><h2>Profit after costs by {dim === "hour" ? "hour" : dim}</h2><Seg label="Group by" value={dim} onChange={setDim} options={[["stock", "Stock"], ["setup", "Setup"], ["hour", "Hour"]]} /></div>
            <HBars rows={r.by[dim].map((s) => ({ key: s.key, label: name(s), value: s.net, tip: `${count(s.trades, "trade")}, ${pct(s.win_rate * 100, 0)} won, ${usd(s.cost)} in costs${dim === "hour" ? `. ${hourInIsrael(days, s.key)} in Israel` : ""}` }))} />
            {dim === "hour" && <p className="tiny">Hours are New York time. 10:00 is {hourInIsrael(days, "10:00")} in Israel.</p>}</section>
          <section className="panel"><h2>What costs were made of</h2><CostSplit costs={r.costs} /></section>
        </div>
        {r.by_version.length > 1 && <section className="panel"><h2>By settings version</h2><div className="scroll"><table><thead><tr><th>Version</th><th className="n">Trades</th><th className="n">Per trade</th><th className="n">After costs</th></tr></thead><tbody>{r.by_version.map((v) => <tr key={v.version}><td>{v.version}</td><td className="n">{v.trades}</td><td className={`n ${tone(v.per_trade)}`}>{signed(v.per_trade)}</td><td className={`n ${tone(v.net)}`}>{signed(v.net)}</td></tr>)}</tbody></table></div></section>}
        <section className="panel"><h2>Trades</h2>{r.trades.length < r.count && <p className="muted">The newest {num(r.trades.length)} of {num(r.count)} trades. The export has all of them.</p>}<TradeTable trades={r.trades} dates /></section>
      </>}
    </>
  );
}
