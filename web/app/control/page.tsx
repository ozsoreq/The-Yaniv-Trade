"use client";

import { useEffect, useState } from "react";
import { addPasskey } from "@/components/Login";
import { useStatus } from "@/components/Shell";
import { Failed, Icon, Loading, Notice, Pass, TypeToConfirm } from "@/components/ui";
import { api, setToken } from "@/lib/api";
import { count, day, num, pct, signed, usd } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import type { Fees, Mode, Summary } from "@/lib/types";

type Gate = { gate: number; title: string; needs: string; passed: boolean; checks: { name: string; ok: boolean; detail: string }[]; at: string | null };
type Gates = { gates: Gate[]; live_locked: string | null; trial: { active?: boolean; start?: string; days: number; needed: number }; live_cap: { usd: number; since: string } | null; scale_up_blocked: string | null };
type Weights = { version: number; status: string; note: string; created_at: string; trained_from: string | null; trained_to: string | null; metrics: { kind?: string; current?: Summary; new?: Summary; fit_quality?: { correlation: number; samples: number }; source?: string } | null };
const when = (iso: string) => new Date(/Z|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });

export default function Control() {
  const g = useData<Gates>("/gates");
  const { status, reload } = useStatus();
  if (!g.data || !status) return <Loading error={g.error} />;
  const refresh = async () => { await Promise.all([g.reload(), reload()]); };
  return (
    <>
      <div className="head"><div><h1>Mode and gates</h1><p className="muted">Real money stays locked until gates 1 to 4 have passed on real prices.</p></div></div>
      <div className="cols"><ModePanel g={g.data} mode={status.mode} reload={refresh} /><TrialPanel g={g.data} mode={status.mode} reload={refresh} /></div>
      <GateList gates={g.data.gates} reload={refresh} />
      <WeightsPanel />
      <FeesPanel />
      <div className="cols"><FeedChecks /><Audit /></div>
      <Account />
    </>
  );
}

function ModePanel({ g, mode, reload }: { g: Gates; mode: Mode; reload: () => Promise<void> }) {
  const [asking, setAsking] = useState<"live" | "size" | null>(null);
  const { error, busy, run } = useAction();
  const go = (path: string, body: object) => run(async () => { await api.post(path, body); await reload(); });
  return (
    <section className="panel"><h2>Mode: {mode === "live" ? "Live, real money" : "Paper, pretend money"}</h2>
      {mode === "paper" ? <><p className="muted">{g.live_locked ?? "Gates 1 to 4 have passed. Live trading is available."}</p>
        <div className="row"><button className="btn danger" disabled={!!g.live_locked || busy} onClick={() => setAsking("live")}>Switch to live…</button></div></>
        : <><p className="muted">The system returns to paper by itself if the account falls 5% from its highest point.</p><div className="row"><button className="btn" disabled={busy} onClick={() => void go("/mode", { mode: "paper" })}>Return to paper</button></div></>}
      {g.live_cap && <><p>Largest position: <b>{usd(g.live_cap.usd, 0)}</b> since {day(g.live_cap.since)}.</p>
        <div className="row"><button className="btn" disabled={!!g.scale_up_blocked || busy} onClick={() => setAsking("size")}>Double it…</button>{g.scale_up_blocked && <span className="small muted" style={{ flex: 1 }}>{g.scale_up_blocked}</span>}</div></>}
      <Failed text={error} />
      {asking === "live" && <TypeToConfirm danger title="Trade with real money?" phrase="TRADE REAL MONEY" button="Switch to live" onClose={() => setAsking(null)} onConfirm={(confirm) => go("/mode", { mode: "live", confirm })}>
        <p>The engine will place real orders in your tastytrade account, with positions of up to {usd(g.live_cap?.usd ?? 750, 0)} each. You can lose money.</p>{g.trial.active && <p>This ends the paper trial.</p>}</TypeToConfirm>}
      {asking === "size" && g.live_cap && <TypeToConfirm danger title={`Allow positions of up to ${usd(g.live_cap.usd * 2, 0)}?`} phrase="DOUBLE" button="Double the size" onClose={() => setAsking(null)} onConfirm={(confirm) => go("/scale-up", { confirm })}><p>Gains and losses both become about twice as large. The limit of 25% of the account in one stock still applies.</p></TypeToConfirm>}
    </section>
  );
}

function TrialPanel({ g, mode, reload }: { g: Gates; mode: Mode; reload: () => Promise<void> }) {
  const [ending, setEnding] = useState(false);
  const { error, busy, run } = useAction();
  const t = g.trial;
  return (
    <section className="panel"><h2>Paper trial</h2>
      {t.active ? <><p><b>{t.days} of {t.needed}</b> trading days, since {day(t.start!)}. Settings are locked until it ends.</p><progress max={t.needed} value={Math.min(t.days, t.needed)} style={{ width: "100%", accentColor: "var(--accent)" }} />
        <div className="row"><button className="btn" onClick={() => setEnding(true)}>End the trial early…</button></div></>
        : <><p className="muted">Runs one fixed setup on live prices for {t.needed} trading days, with every setting locked. Gates 1 to 3 come first.</p>
          <div className="row"><button className="btn" disabled={busy || mode === "live"} onClick={() => void run(async () => { await api.post("/trial/start"); await reload(); })}>Start the paper trial</button></div></>}
      <Failed text={error} />
      {ending && <TypeToConfirm title="End the paper trial?" phrase="END TRIAL" button="End trial" onClose={() => setEnding(false)} onConfirm={(confirm) => run(async () => { await api.post("/trial/end", { confirm }); await reload(); })}><p>The {count(t.days, "day")} so far will not count. A new trial starts from zero.</p></TypeToConfirm>}
    </section>
  );
}

function GateList({ gates, reload }: { gates: Gate[]; reload: () => Promise<void> }) {
  const { error, busy, run } = useAction();
  return (
    <section className="panel"><h2>Gates</h2><Failed text={error} />
      <div className="caps">{gates.map((x) => (
        <div className="cap" key={x.gate}><span style={{ marginTop: 2 }}><Pass ok={x.passed ? true : x.at ? false : null} /></span>
          <div className="cap-main"><b>{x.gate}. {x.title}</b><p className="muted">{x.needs}</p>
            {x.checks.length > 0 && <ul className="check-list small" style={{ marginTop: 6 }}>{x.checks.map((c) => <li key={c.name}><Icon name={c.ok ? "ok" : "no"} color={c.ok ? "var(--good-mark)" : "var(--bad-mark)"} /><span>{c.name}: <span className="muted">{c.detail}</span></span></li>)}</ul>}</div>
          <div className="cap-set">{[1, 3, 4, 5].includes(x.gate) && <button className="btn small" disabled={busy} onClick={() => void run(async () => { await api.post(`/gates/${x.gate}/check`); await reload(); })}>Check now</button>}
            {x.gate === 2 && <span className="small muted">Command line: yaniv gate 2</span>}{x.gate === 6 && <span className="small muted">Use “Double it” above</span>}{x.at && <span className="tiny">Checked {when(x.at)}</span>}</div></div>))}</div>
    </section>
  );
}

function WeightsPanel() {
  const { data, reload, error } = useData<Weights[]>("/weights");
  const act = useAction();
  if (!data) return <Loading error={error} />;
  const decide = (v: number, d: "approve" | "reject") => void act.run(async () => { await api.post(`/weights/${v}/${d}`); await reload(); });
  return (
    <section className="panel"><h2>Signal weights</h2><p className="muted">Refitted every Saturday. New weights are offered here only if they beat the current ones on 20 days they have not seen, and they start only when you approve them.</p>
      {data.find((w) => w.status === "active")?.metrics?.kind === "starting" && <Notice kind="warn">The active weights were set by hand as a starting point. They have not been fitted to real prices, so do not expect them to make money.</Notice>}
      <Failed text={act.error} />
      <div className="scroll"><table><thead><tr><th>Version</th><th>Status</th><th>What we know</th><th className="n">Unseen days, current</th><th className="n">Unseen days, new</th><th /></tr></thead>
        <tbody>{data.map((w) => <tr key={w.version}><td>{w.version}<br /><span className="tiny">{when(w.created_at)}</span></td><td>{w.status === "proposed" ? <b>Waiting for you</b> : w.status[0].toUpperCase() + w.status.slice(1)}</td>
          <td className="wide">{w.note}{w.trained_from && <><br /><span className="tiny">Fitted on {day(w.trained_from)} to {day(w.trained_to!)}{w.metrics?.source === "synthetic" && ", made-up prices"}</span></>}</td>
          <td className="n">{w.metrics?.current ? signed(w.metrics.current.net) : "–"}</td><td className="n">{w.metrics?.new ? signed(w.metrics.new.net) : "–"}</td>
          <td className="n">{w.status === "proposed" && <span className="row end"><button className="btn small" disabled={act.busy} onClick={() => decide(w.version, "reject")}>Reject</button><button className="btn small primary" disabled={act.busy} onClick={() => decide(w.version, "approve")}>Approve</button></span>}</td></tr>)}</tbody></table></div>
    </section>
  );
}

const LABELS: Record<string, string> = {
  commission_per_share: "Commission per share", commission_min: "Minimum commission", clearing_per_share: "Clearing per share", data_monthly: "Live data a month",
  sec_per_million: "SEC fee per $1 million sold", finra_per_share: "FINRA fee per share sold", finra_max: "FINRA fee, highest", server_monthly: "Server a month", database_monthly: "Database a month", interface_monthly: "Interface a month",
  storage_monthly: "Storage a month", server_hourly: "Server an hour", storage_gb_monthly: "Storage per GB a month",
};

function FeesPanel() {
  const { data, reload, error } = useData<{ doc: Fees; versions: { version: number }[] }>("/fees");
  const [doc, setDoc] = useState<Fees | null>(null);
  const [from, setFrom] = useState("");
  const [done, setDone] = useState(false);
  const act = useAction();
  useEffect(() => { if (data) { setDoc(data.doc); setFrom(new Date().toISOString().slice(0, 10)); } }, [data]);
  if (!data || !doc) return <Loading error={error} />;
  const edit = (f: (d: Fees) => void) => { const d = structuredClone(doc); f(d); setDoc(d); setDone(false); };
  const box = (label: string, value: number, on: (v: number) => void) => <label className="field" key={label}><span>{label}</span><input type="number" min={0} step="any" defaultValue={value} onChange={(e) => { const v = e.target.valueAsNumber; if (Number.isFinite(v)) on(v); }} /></label>;
  const dirty = JSON.stringify(doc) !== JSON.stringify(data.doc);
  const grid = { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))", gap: 14 } as const;
  return (
    <section className="panel" key={data.versions[0]?.version}><div className="panel-head"><h2>Fees and service prices</h2><span className="tag">Applies from {day(data.doc.applies_from)}</span></div>
      <p className="muted">In dollars. Old tests keep the prices they were run with.</p>
      <div style={grid}><label className="field"><span>Broker used for trading costs</span><select value={doc.active_broker} onChange={(e) => edit((d) => { d.active_broker = e.target.value; })}>{Object.entries(doc.brokers).map(([k, b]) => <option key={k} value={k}>{b.label}</option>)}</select></label>
        {box("Assumed slippage per share", doc.slippage_per_share, (v) => edit((d) => { d.slippage_per_share = v; }))}{box("Tax on profit, %", doc.tax_pct, (v) => edit((d) => { d.tax_pct = v; }))}
        {Object.entries(doc.regulatory).map(([k, v]) => box(LABELS[k] ?? k, v, (x) => edit((d) => { d.regulatory[k] = x; })))}{Object.entries(doc.hosting).map(([k, v]) => box(LABELS[k] ?? k, v, (x) => edit((d) => { d.hosting[k] = x; })))}</div>
      <details><summary className="strong" style={{ cursor: "pointer" }}>Prices of each broker</summary><div className="stack" style={{ marginTop: 12 }}>{Object.entries(doc.brokers).map(([k, b]) => <div className="stack tight" key={k}><h3>{b.label}</h3><div style={grid}>{Object.entries(b).filter(([, v]) => typeof v === "number").map(([f, v]) => box(LABELS[f] ?? f, v as number, (x) => edit((d) => { (d.brokers[k] as Record<string, unknown>)[f] = x; })))}</div></div>)}</div></details>
      <Failed text={act.error} />
      <div className="row" style={{ alignItems: "end" }}><label className="field"><span>Applies from</span><input type="date" required value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <button className="btn primary" disabled={act.busy || !dirty || !from} onClick={() => void act.run(async () => { await api.put("/fees", { doc, applies_from: from }); await reload(); setDone(true); })}>Save prices</button>{done && !dirty && <span className="muted" role="status">Saved</span>}</div>
    </section>
  );
}

function FeedChecks() {
  const { data } = useData<{ day: string; symbol: string; coverage: number | null; missing_minutes: number | null }[]>("/feed-checks");
  const days = [...new Set(data?.map((r) => r.day))].slice(0, 8);
  return <section className="panel"><h2>Is the live feed complete?</h2><p className="muted">Every evening, the day’s live volume is compared with Alpaca’s full record.</p>
    {days.length ? <table><thead><tr><th>Day</th><th>Lowest coverage</th><th className="n">Missing minutes</th></tr></thead><tbody>{days.map((d) => {
      const rows = data!.filter((r) => r.day === d && r.coverage !== null), worst = rows.reduce((a, b) => (b.coverage! < a.coverage! ? b : a), rows[0]);
      return <tr key={d}><td>{day(d)}</td><td>{worst ? `${worst.symbol}, ${pct(worst.coverage! * 100, 0)}` : "–"}</td><td className="n">{num(rows.reduce((n, r) => n + (r.missing_minutes ?? 0), 0))}</td></tr>;
    })}</tbody></table> : <p className="muted">No checks yet. They need live prices and an Alpaca key.</p>}</section>;
}

function Audit() {
  const { data } = useData<{ id: number; at: string; who: string; action: string }[]>("/audit");
  return <section className="panel"><h2>Change log</h2>{data?.length ? <ol className="log" style={{ maxHeight: 320 }}>{data.map((a) => <li key={a.id} style={{ gridTemplateColumns: "130px minmax(0, 1fr)" }}><time>{when(a.at)}</time><span>{a.action[0].toUpperCase() + a.action.slice(1)} <span className="muted">by {a.who === "owner" ? "you" : `the ${a.who}`}</span></span></li>)}</ol> : <p className="muted">Nothing yet.</p>}</section>;
}

function Account() {
  const { data } = useData<{ login_needed: boolean }>("/auth/status");
  const act = useAction();
  const [added, setAdded] = useState(false);
  if (!data?.login_needed) return null;
  return <section className="panel"><h2>Sign-in</h2><p className="muted">Add a second passkey, for example on your phone, so losing one device does not lock you out.</p><Failed text={act.error} />
    <div className="row"><button className="btn" disabled={act.busy} onClick={() => void act.run(async () => { setToken(await addPasskey("", `Added ${new Date().toLocaleDateString("en-GB")}`)); setAdded(true); })}>Add another passkey</button><button className="btn" onClick={() => setToken("")}>Sign out</button>{added && <span className="muted" role="status">Added</span>}</div></section>;
}
