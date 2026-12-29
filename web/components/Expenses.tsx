"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { CostSplit, HBars } from "@/components/charts";
import { Failed, Loading, Notice, Seg, Stat } from "@/components/ui";
import { SETUPS, count, day, num, pct, signed, tone, usd } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { Expenses as Data } from "@/lib/types";

export function Expenses({ id, variant }: { id: string; variant?: number }) {
  const [what, setWhat] = useState({ trade_share: 1, size_mult: 1, slippage_mult: 1 });
  const [asked, ask] = useState(what);
  useEffect(() => { const t = setTimeout(() => ask(what), 250); return () => clearTimeout(t); }, [what]);
  const [dim, setDim] = useState<"stock" | "setup" | "hour">("stock");
  const base = `/tests/${id}/expenses?variant=${variant ?? 0}`;
  const { data: x, error } = useData<Data>(base);
  const { data: y, error: e2 } = useData<Data>(`${base}&${new URLSearchParams(Object.entries(asked).map(([k, v]) => [k, String(v)]))}`);
  const [kept, keep] = useState<Data | null>(null);
  useEffect(() => { if (y) keep(y); }, [y]);
  if (!x) return <Loading error={error} />;
  const w = y ?? kept ?? x;
  const slider = (k: keyof typeof what, label: string, min: number, max: number, step: number) => <label className="field"><span>{label}: {k === "trade_share" ? pct(what[k] * 100, 0) : `${num(what[k], 2)}×`}</span><input type="range" min={min} max={max} step={step} value={what[k]} onChange={(e) => setWhat({ ...what, [k]: e.target.valueAsNumber })} /></label>;
  const est = <span className="tag">Estimated</span>, known = <span className="tag">Known</span>;
  return (
    <div className="column">
      {x.short_run && <Notice kind="warn">This test covers {count(x.days, "trading day")}. Fewer than 20 is too short for a reliable monthly bill.</Notice>}
      <section className="panel"><h2>Profit before and after costs</h2><dl className="stats"><Stat label="Before costs" value={signed(x.gross)} /><Stat label="Costs" value={usd(x.cost)} note={x.trades ? `${usd(x.cost / x.trades, 3)} per trade` : undefined} /><Stat label="What is left" value={signed(x.net)} tone={tone(x.net)} /></dl></section>
      <div className="cols">
        <section className="panel"><h2>Estimated monthly bill</h2>
          <table><tbody>
            <tr><td>Trading costs, for 21 trading days</td><td>{est}</td><td className="n">{usd(x.monthly.trading)}</td></tr><tr><td>Server</td><td>{est}</td><td className="n">{usd(x.monthly.server)}</td></tr><tr><td>Data</td><td>{known}</td><td className="n">{usd(x.monthly.data)}</td></tr>
            <tr><td>Storage and database</td><td>{known}</td><td className="n">{usd(x.monthly.storage + x.monthly.database)}</td></tr><tr><td className="strong">Total</td><td>{est}</td><td className="n strong">{usd(x.monthly.total)}</td></tr>
            <tr><td>Gain needed each month to break even</td><td /><td className="n strong">{pct(x.monthly.break_even_pct, 2)}</td></tr><tr><td>Tax on a month like this, at {num(x.tax.pct, 1)}%</td><td>{est}</td><td className="n">{usd(x.tax.amount)}</td></tr></tbody></table>
          <p className="tiny">Your tax treatment is not settled. Change the rate, and every other price, on the <Link href="/control#fees">Control screen</Link>.</p></section>
        <section className="panel"><h2>Costs by type</h2><CostSplit labels costs={Object.fromEntries(x.by_type.map((t) => [t.type, t.amount]))} /></section>
        <section className="panel"><div className="panel-head"><h2>Where costs are worst</h2><Seg label="Group by" value={dim} onChange={setDim} options={[["stock", "Stock"], ["setup", "Setup"], ["hour", "Hour"]]} /></div>
          {x.where[dim].length ? <HBars diverging={false} format={(v) => usd(v, 3)} rows={x.where[dim].map((r) => ({ key: r.key, label: dim === "setup" ? SETUPS[r.key] ?? r.key : r.key, value: r.per_trade, tip: `${count(r.trades, "trade")}, cost for each one` }))} /> : <p className="muted">No trades.</p>}<p className="tiny">Cost for each trade</p></section>
        <section className="panel"><h2>What if</h2><Failed text={e2} />{slider("trade_share", "Trades kept", 0.1, 1, 0.05)}{slider("size_mult", "Position size", 0.25, 4, 0.25)}{slider("slippage_mult", "Slippage", 0, 5, 0.25)}
          <dl className="stats"><Stat label="Left after costs" value={signed(w.net)} tone={tone(w.net)} /><Stat label="Monthly bill" value={usd(w.monthly.total)} /><Stat label="Gain to break even" value={pct(w.monthly.break_even_pct, 2)} /></dl></section>
      </div>
      <section className="panel"><h2>The same trades at other brokers</h2><div className="scroll"><table className="fold three"><thead><tr><th>Broker</th><th className="n">Fees, known</th><th className="n">Per trade, with spread and slippage</th><th className="n">Live data a month</th><th className="n">Whole month</th><th className="n">Gain to break even</th></tr></thead>
        <tbody>{x.brokers.map((b) => <tr key={b.key}><td>{b.label}{b.note && <><br /><span className="tiny">{b.note}</span></>}</td><td className="n" data-k="Fees, known">{usd(b.known_fees)}</td><td className="n" data-k="Per trade, all in">{usd(b.per_trade, 3)}</td><td className="n" data-k="Live data a month">{usd(b.data_monthly)}</td><td className="n strong" data-k="Whole month">{usd(b.monthly_total)}</td><td className="n" data-k="Gain to break even">{pct(b.break_even_pct, 2)}</td></tr>)}</tbody></table></div></section>
      <section className="panel"><h2>Cost of the test itself</h2><dl className="kv"><dt>Server time</dt><dd>{x.test_itself.server_hours < 0.1 ? `${num(x.test_itself.server_hours * 3600)} seconds` : `${num(x.test_itself.server_hours, 1)} hours`}, {usd(x.test_itself.server_cost, 4)} {est}</dd><dt>Stored prices used</dt><dd>{num(x.test_itself.storage_gb * 1000)} MB, {usd(x.test_itself.storage_cost, 4)} a month {known}</dd></dl>
        <p className="tiny">Uses the prices that applied from {day(x.fees_from)}. An old test keeps the prices it was run with.</p></section>
    </div>
  );
}
