"use client";

import Link from "next/link";
import { useState } from "react";
import { TradeTable } from "@/components/Trades";
import { CostSplit, DayBars, HBars } from "@/components/charts";
import { PlayResultsPanel } from "@/components/Strategies";
import { useStatus } from "@/components/Shell";
import { Failed, Figures, Head, Icon, Loading, Seg } from "@/components/ui";
import { api } from "@/lib/api";
import { SETUPS, count, day, hourInIsrael, modeName, num, nyDay, pct, signed, tone, usd } from "@/lib/format";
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
  const plays = mode === "paper" && status?.five_minutes === false;
  const start = range === "all" ? "" : `&start=${back(Number(range))}`;
  const { data: r, error } = useData<Results>(mode && !plays ? `/results?mode=${mode}${start}` : null, 60_000);
  const { run, error: exportError, busy } = useAction();
  const days = r?.days.length ? r.days.map((d) => d.day) : [nyDay(Date.now() / 1000)];
  if (plays) return (
    <>
      <Head title="Results" actions={<Seg label="Mode" value={mode} onChange={pick} options={[["paper", "Mock"], ["live", "Live"]]} />}>Both strategies in Mock, after costs. Tests never appear on this screen.</Head>
      <PlayResultsPanel p={null} />
    </>
  );
  const name = (s: Slice) => (dim === "setup" ? SETUPS[s.key] ?? s.key : s.key);
  return (
    <>
      <Head title="Results" actions={<><Seg label="Mode" value={mode ?? "paper"} onChange={pick} options={[["paper", "Mock"], ["live", "Live"]]} />
          <Seg label="Period" value={range} onChange={setRange} options={[["30", "30 days"], ["90", "90 days"], ["all", "All"]]} />
          <button className="btn" disabled={busy || !r?.count} onClick={() => void run(() => api.download(`/results/export.csv?mode=${mode}${start}`, `trades-${modeName(mode!)}.csv`))}>Export with shekels</button></>}>Everything here is after costs. Test runs never appear on this screen.</Head>
      <Failed text={exportError} />
      {!r ? <Loading error={error} /> : !r.days.length && !r.count ? (
        <section className="panel"><div className="empty"><span className="orb"><Icon name="chart" size={20} /></span><h2>No {modeName(mode ?? "paper")} results yet</h2><p>{mode === "live" ? "Live results start once real money is unlocked. That takes gates 1 to 4." : "Mock results appear after the first full day of Mock. To see trades now, replay a past day on the Test screen."}</p>
          <Link className="btn primary" href="/test"><Icon name="play" />Replay a past day</Link></div></section>
      ) : <>
        <section className="panel"><Figures main={{ label: "Profit after costs", value: signed(r.net), tone: tone(r.net), note: `${signed(r.gross)} before costs` }} rest={[
          { label: "Won", value: r.win_rate === null ? "–" : pct(r.win_rate * 100, 0), note: "Of all trades" },
          { label: "Trades", value: num(r.count), note: r.days.length ? count(r.days.length, "full trading day") : "Today is not over yet" },
          { label: "Largest drop", value: usd(r.largest_drop), note: "In a day" },
          { label: "Went to costs", value: usd(r.cost), note: r.count ? `${usd(r.cost / r.count, 3)} per trade` : undefined },
          { label: "Running cost", value: usd(r.running_monthly), note: "A month, not included here: server, data and storage" },
        ]} /></section>
        {r.days.length > 0 && <section className="panel"><div className="panel-head"><h2>By day</h2><button className="link small" onClick={() => setTable(!table)}>{table ? "Show as a chart" : "Show as a table"}</button></div>
          {table ? <div className="scroll"><table className="fold three"><thead><tr><th>Day</th><th className="n">Trades</th><th className="n">Won</th><th className="n">Costs</th><th className="n">Largest drop</th><th className="n">After costs</th><th className="n">Settings</th></tr></thead>
            <tbody>{[...r.days].reverse().map((d) => <tr key={d.day}><td>{day(d.day)}</td><td className="n" data-k="Trades">{d.trades}</td><td className="n" data-k="Won">{d.wins}</td><td className="n" data-k="Costs">{usd(d.cost)}</td><td className="n" data-k="Largest drop">{usd(d.largest_drop ?? 0)}</td><td className={`n strong ${tone(d.net)}`} data-k="After costs">{signed(d.net)}</td><td className="n" data-k="Settings">v{d.settings_version}</td></tr>)}</tbody></table></div>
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
