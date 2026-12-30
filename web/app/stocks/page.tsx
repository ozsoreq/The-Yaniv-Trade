"use client";

import Link from "next/link";
import { useState } from "react";
import { Confirm, Failed, Head, Loading } from "@/components/ui";
import { api } from "@/lib/api";
import { day, dayRange, nyDay } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import type { CalEvent, Report, StockRow } from "@/lib/types";

const reportDate = (r: Report | null) => (!r ? "Not known" : r.confirmed ? `${day(r.day)}${r.time ? `, ${r.time}` : ""}` : `Around ${dayRange(r.day, r.end_day ?? r.day)}`);

export default function Stocks() {
  const { data, error } = useData<StockRow[]>("/stocks");
  if (!data) return <Loading error={error} />;
  const groups = [...new Set(data.map((s) => s.group))];
  return (
    <>
      <Head title="Stocks">The {data.length} stocks the system trades. Until you confirm an earnings date, a stock is not traded during its whole estimated window.</Head>
      <section className="panel"><div className="scroll"><table className="fold">
        <thead><tr><th>Stock</th><th>Group</th><th>How we trade it</th><th>Next earnings report</th><th>Traded</th></tr></thead>
        <tbody>{groups.flatMap((g) => data.filter((s) => s.group === g).map((s) => <tr key={s.symbol}>
          <td className="nowrap"><Link href={`/stocks/${s.symbol}`} className="stock-link"><b>{s.symbol}</b><span>{s.name}</span></Link></td>
          <td className="muted nowrap corner">{s.group}</td>
          <td className="wide">{s.how}</td>
          <td className="nowrap" data-k="Next earnings report">{reportDate(s.next_report)}{s.next_report && !s.next_report.confirmed && <><br /><span className="tiny">Not confirmed</span></>}</td>
          <td data-k="Traded">{s.active ? "Yes" : <b>No</b>}</td></tr>))}</tbody>
      </table></div></section>
      <Calendar symbols={data.map((s) => s.symbol)} />
    </>
  );
}

function Calendar({ symbols }: { symbols: string[] }) {
  const { data, reload, error } = useData<{ events: CalEvent[]; kinds: Record<string, string>; far_days: number }>("/calendar");
  const blank = { kind: "fed", day: "", time: "", symbol: "", title: "" };
  const [f, set] = useState(blank);
  const [asking, setAsking] = useState(false);
  const action = useAction();
  if (!data) return <Loading error={error} />;
  const today = nyDay(Date.now() / 1000);
  const add = (far: boolean) => action.run(async () => { await api.post("/calendar", { ...f, far, time: f.time || null, symbol: f.symbol || null }); set(blank); await reload(); });
  return (
    <section className="panel">
      <h2>Events that pause trading, next {data.far_days} days</h2>
      {data.events.length ? <div className="scroll"><table className="fold three"><thead><tr><th>Day</th><th>Time, New York</th><th>Event</th><th>Stock</th><th>Source</th><th /></tr></thead>
        <tbody>{data.events.map((e) => <tr key={e.id}><td className="nowrap">{e.end_day && e.end_day !== e.day ? dayRange(e.day, e.end_day) : day(e.day)}</td><td data-k="Time, New York">{e.time ?? "Not known"}</td><td className="full">{e.title || data.kinds[e.kind]}</td><td data-k="Stock">{e.symbol ?? "All"}</td>
          <td className="small muted" data-k="Source">{e.source}{!e.confirmed && ", not confirmed"}</td><td className="n corner"><button className="link small" disabled={action.busy} onClick={() => void action.run(async () => { await api.del(`/calendar/${e.id}`); await reload(); })}>Remove</button></td></tr>)}</tbody></table></div> : <p className="muted">None.</p>}
      <h3 className="rule">Add an event</h3>
      <form className="form-row" onSubmit={(e) => { e.preventDefault(); if (f.day > nyDay(Date.now() / 1000 + data.far_days * 86400)) setAsking(true); else void add(false); }}>
        <label className="field"><span>Kind</span><select value={f.kind} onChange={(e) => set({ ...f, kind: e.target.value })}>{Object.entries(data.kinds).filter(([k]) => k !== "earnings").map(([k, v]) => <option key={k} value={k}>{v[0].toUpperCase() + v.slice(1)}</option>)}</select></label>
        <label className="field"><span>Day</span><input type="date" required min={today} value={f.day} onChange={(e) => set({ ...f, day: e.target.value })} /></label>
        <label className="field"><span>Time, New York</span><input type="time" value={f.time} onChange={(e) => set({ ...f, time: e.target.value })} /></label>
        <label className="field"><span>Stock</span><select value={f.symbol} onChange={(e) => set({ ...f, symbol: e.target.value })}><option value="">All</option>{symbols.map((s) => <option key={s}>{s}</option>)}</select></label>
        <label className="field"><span>Name (optional)</span><input type="text" maxLength={120} value={f.title} onChange={(e) => set({ ...f, title: e.target.value })} /></label>
        <button className="btn" disabled={action.busy || !f.day}>Add event</button>
      </form>
      <p className="small muted">A Fed decision, inflation report or jobs report pauses the hours around it. Any other event for all stocks pauses the whole day.</p>
      {!asking && <Failed text={action.error} />}
      {asking && f.day && <Confirm title="Is the year right?" button="Yes, add it" error={action.error} onClose={() => setAsking(false)} onConfirm={() => add(true)}><p>{day(f.day)} is more than {data.far_days} days away.</p></Confirm>}
    </section>
  );
}
