"use client";

import Link from "next/link";
import { use, useState } from "react";
import { HBars } from "@/components/charts";
import { ProfileChart } from "@/components/ProfileChart";
import { Failed, Loading } from "@/components/ui";
import { api } from "@/lib/api";
import { SETUPS, count, day, num, signedPct, usd } from "@/lib/format";
import { useAction, useData, useDraft, useUnsaved } from "@/lib/hooks";
import type { Breakdown, CalEvent, Capabilities, Report } from "@/lib/types";

type Instructions = { active: boolean; moves_it: string; how: string; stay_out: string; notes: string };
type Follow = { beta: number | null; correlation: number | null } | null;
type Stock = {
  symbol: string; name: string; group: string; instructions: Instructions; instructions_version: number; settings_version: number;
  settings: Record<string, Record<string, unknown>>; overrides: Record<string, Record<string, unknown>>; company: { earnings_move: string; earnings_source: string };
  fundamentals: { period: string; revenue: number | null; eps: number | null; net_margin: number | null; source: string }[];
  next_reports: Report[]; past_reports: Report[]; events: CalEvent[]; profile: ({ as_of: string; days: number } & Record<string, number[]>) | null;
  behavior: { days: number; guide: string; vs_guide: Follow; group: string; peers: string[]; vs_group: Follow } | null; by: Breakdown;
};

export default function StockPage({ params }: { params: Promise<{ symbol: string }> }) {
  const { symbol } = use(params);
  const { data: s, error, reload } = useData<Stock>(`/stocks/${encodeURIComponent(symbol)}`);
  const { data: caps } = useData<Capabilities>("/capabilities");
  if (!s) return <Loading error={error} />;
  const next = s.next_reports[0];
  const trades = s.by.setup.reduce((n, r) => n + r.trades, 0);
  return (
    <>
      <div className="head"><div><p className="small"><Link href="/stocks">← All stocks</Link></p><h1>{s.symbol}, {s.name}</h1><p className="muted">{s.group}{!s.instructions.active && ". Not traded at the moment"}</p></div></div>
      <div className="cols wide-left">
        <div className="stack" style={{ gap: 20 }}>
          <Edit key={s.symbol} s={s} locked={caps?.locked ?? false} reload={reload} />
          <section className="panel"><div className="panel-head"><h2>A normal day</h2>{s.profile && <span className="tiny">From {s.profile.days} earlier days, for {day(s.profile.as_of)}</span>}</div>
            {s.profile ? <ProfileChart p={s.profile} /> : <p className="muted">Shown once at least five days of prices are stored. Until then this stock is not traded.</p>}
            {s.behavior && <dl className="kv small"><dt>Against {s.behavior.guide}</dt><dd><Moves f={s.behavior.vs_guide} /></dd>{s.behavior.vs_group && <><dt>Against {s.behavior.peers.join(", ")}</dt><dd><Moves f={s.behavior.vs_group} /></dd></>}</dl>}</section>
          <section className="panel"><h2>Company results</h2>
            {s.fundamentals.length ? <div className="scroll"><table><thead><tr><th>Period</th><th className="n">Revenue</th><th className="n">Earnings per share</th><th className="n">Net margin</th><th>Source</th></tr></thead>
              <tbody>{s.fundamentals.map((f) => <tr key={f.period}><td>{f.period}</td><td className="n">{f.revenue ? `$${num(f.revenue / 1e9, 1)}bn` : "–"}</td><td className="n">{f.eps !== null ? usd(f.eps) : "–"}</td><td className="n">{f.net_margin !== null ? `${num(f.net_margin * 100, 0)}%` : "–"}</td><td className="small muted">{f.source}</td></tr>)}</tbody></table></div> : <p className="muted">None stored.</p>}</section>
        </div>
        <div className="stack" style={{ gap: 20 }}>
          <Earnings s={s} next={next} reload={reload} />
          <section className="panel"><h2>Our record</h2>{trades ? <><HBars rows={s.by.setup.map((r) => ({ key: r.key, label: SETUPS[r.key] ?? r.key, value: r.net, tip: `${count(r.trades, "trade")}, ${num(r.win_rate * 100)}% won` }))} /><p className="tiny">{count(trades, "trade")}, after costs</p></> : <p className="muted">No trades in this mode yet.</p>}</section>
          <section className="panel"><div className="panel-head"><h2>Settings of its own</h2><Link href="/capabilities" className="small">Change</Link></div>
            {caps && Object.keys(s.overrides).length ? <dl className="kv small">{caps.meta.filter((c) => s.overrides[c.key]).flatMap((c) => Object.entries(s.overrides[c.key]).map(([k, v]) => {
              const p = c.params.find((x) => x.key === k);
              return [<dt key={c.key + k}>{c.label}{p && k !== c.params[0].key ? `, ${p.label.toLowerCase()}` : ""}</dt>, <dd key={c.key + k + "v"}>{p ? `${v} ${p.unit}` : v ? "On" : "Off"}</dd>];
            }))}</dl> : <p className="muted">Same as all stocks.</p>}</section>
          {s.events.length > 0 && <section className="panel"><h2>Coming events</h2><dl className="kv small">{s.events.map((e) => [<dt key={e.id}>{day(e.day, false)}</dt>, <dd key={`${e.id}v`}>{e.title || e.kind}{e.time && `, ${e.time}`}</dd>])}</dl></section>}
        </div>
      </div>
    </>
  );
}

const Moves = ({ f }: { f: Follow }) => <>{f?.beta === null || !f ? "Not enough data" : `Moves ${num(f.beta, 2)}% for each 1%, with a correlation of ${num(f.correlation ?? 0, 2)}`}</>;

function Edit({ s, locked, reload }: { s: Stock; locked: boolean; reload: () => Promise<void> }) {
  const [draft, set] = useDraft(`stock-${s.symbol}`, s.instructions, s.instructions_version);
  const f = draft ?? s.instructions;
  const [done, setDone] = useState(false);
  const { busy, error, run } = useAction();
  const keys = ["active", "moves_it", "how", "stay_out", "notes"] as const;
  const dirty = keys.some((k) => f[k] !== s.instructions[k]);
  useUnsaved(dirty);
  const area = (k: "moves_it" | "how" | "stay_out" | "notes", label: string) => <label className="field"><span>{label}</span><textarea value={f[k] ?? ""} disabled={locked} maxLength={k === "notes" ? 2000 : 600} onChange={(e) => { set({ ...f, [k]: e.target.value }); setDone(false); }} /></label>;
  return (
    <section className="panel"><div className="panel-head"><h2>Trading instructions</h2><span className="tag">Version {s.instructions_version}</span></div>
      <label className="check"><input type="checkbox" checked={f.active} disabled={locked} onChange={(e) => { set({ ...f, active: e.target.checked }); setDone(false); }} />Trade this stock</label>
      {area("moves_it", "What moves it")}{area("how", "How we trade it")}{area("stay_out", "Stay out when")}{area("notes", "Your notes")}
      <p className="tiny">These texts are for you. The rules behind them, such as which guide must agree and which reports to avoid, are built into the engine and do not change with the text.</p>
      <Failed text={error} />
      <div className="row"><button className="btn primary" disabled={locked || busy || !dirty} onClick={() => void run(async () => {
        await api.put(`/stocks/${s.symbol}`, { base_version: s.instructions_version, ...Object.fromEntries(keys.map((k) => [k, f[k] ?? ""])) });
        set(null); await reload(); setDone(true);
      })}>Save instructions</button>{done && !dirty && <span className="muted" role="status">Saved</span>}{locked && <span className="muted">Locked during the paper trial</span>}</div>
    </section>
  );
}

function Earnings({ s, next, reload }: { s: Stock; next?: Report; reload: () => Promise<void> }) {
  const [d, setD] = useState("");
  const [t, setT] = useState("");
  const { busy, error, run } = useAction();
  return (
    <section className="panel"><h2>Next earnings report</h2>
      {!next ? <p>Not known.</p> : next.confirmed ? <p><b>{day(next.day)}</b>{next.time ? `, ${next.time} New York` : ", time not known"}. {next.source}.</p>
        : <p>Expected between <b>{day(next.day, false)}</b> and <b>{day(next.end_day ?? next.day)}</b>. This is an estimate, so {s.symbol} is not traded in that window until you enter the real date.</p>}
      <form className="row" style={{ alignItems: "end" }} onSubmit={(e) => { e.preventDefault(); void run(async () => { await api.put(`/stocks/${s.symbol}/earnings`, { day: d, time: t || null }); setD(""); await reload(); }); }}>
        <label className="field"><span>Confirmed day</span><input type="date" required value={d} onChange={(e) => setD(e.target.value)} /></label>
        <label className="field"><span>Time, New York</span><input type="time" value={t} onChange={(e) => setT(e.target.value)} /></label>
        <button className="btn" disabled={busy || !d}>Confirm date</button></form>
      <p className="tiny">Without a time, {s.symbol} is not traded that whole day, nor just after the next open.</p>
      <Failed text={error} />
      <p className="small muted">Usual move on a report: {s.company.earnings_move || "not known"} (<a href={s.company.earnings_source} target="_blank" rel="noreferrer">source</a>).</p>
      {s.past_reports.length > 0 && <div className="scroll"><table><thead><tr><th>Past report</th><th className="n">Next-day move</th></tr></thead><tbody>{s.past_reports.slice(0, 8).map((r) => <tr key={r.id}><td>{day(r.day)}</td><td className="n">{r.reaction_pct === null ? "–" : signedPct(r.reaction_pct)}</td></tr>)}</tbody></table></div>}
    </section>
  );
}
