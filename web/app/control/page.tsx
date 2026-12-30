"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useStatus } from "@/components/Shell";
import { Confirm, Failed, Head, Icon, Loading, Notice, Progress, TypeToConfirm } from "@/components/ui";
import { CHANGED, api, setToken } from "@/lib/api";
import { count, day, modeName, num, nyDay, pct, signed, usd } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import { checkPasskey, createPasskey, passkeyOptions } from "@/lib/passkey";
import type { Change, Fees, Mode, Summary } from "@/lib/types";

type Gate = { gate: number; title: string; needs: string; passed: boolean; checks: { name: string; ok: boolean; detail: string }[]; at: string | null };
type Look = { at: string; from: string; to: string; passed: boolean; net: number; trades: number };
type Gates = { gates: Gate[]; looks: Look[]; live_locked: string | null; trial: { active?: boolean; start?: string; days: number; needed: number }; live_cap: { usd: number; since: string } | null; scale_up_blocked: string | null };
type Weights = { version: number; status: string; note: string; created_at: string; trained_from: string | null; trained_to: string | null; metrics: { kind?: string; current?: Summary; new?: Summary; fit_quality?: { correlation: number; samples: number }; source?: string } | null };
const when = (iso: string) => new Date(/Z|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });

export default function Control() {
  const g = useData<Gates>("/gates");
  const { status, reload } = useStatus();
  if (!g.data || !status) return <Loading error={g.error} />;
  const refresh = async () => { await Promise.all([g.reload(), reload()]); };
  return (
    <>
      <Head title="Mode and gates">Real money stays locked until gates 1 to 4 have passed on real prices.</Head>
      <div className="cols"><ModePanel g={g.data} mode={status.mode} reload={refresh} /><TrialPanel g={g.data} mode={status.mode} reload={refresh} /></div>
      <GateList gates={g.data.gates} looks={g.data.looks} reload={refresh} />
      <WeightsPanel />
      <FeesPanel />
      <div className="cols"><FeedChecks /><Audit /></div>
      <Helper />
      <Account />
    </>
  );
}

function ModePanel({ g, mode, reload }: { g: Gates; mode: Mode; reload: () => Promise<void> }) {
  const [asking, setAsking] = useState<"live" | "size" | null>(null);
  const { error, busy, run, setError } = useAction();
  const close = () => { setAsking(null); setError(""); };
  const go = (path: string, body: object) => run(async () => { await api.post(path, body); await reload(); });
  return (
    <section className="panel"><h2>Mode: {mode === "live" ? "Live, real money" : "Mock, pretend money"}</h2>
      {mode === "paper" ? <><p className="muted">{g.live_locked ?? "Gates 1 to 4 have passed. Live trading is available."}</p>
        <div className="row"><button className="btn danger" disabled={!!g.live_locked || busy} onClick={() => setAsking("live")}>Switch to live…</button></div></>
        : <><p className="muted">The system returns to mock by itself if the account falls 5% from its highest point.</p><div className="row"><button className="btn" disabled={busy} onClick={() => void go("/mode", { mode: "paper" })}>Return to mock</button></div></>}
      {g.live_cap && <><p>Largest position: <b>{usd(g.live_cap.usd, 0)}</b> since {day(g.live_cap.since)}.</p>
        <div className="row"><button className="btn" disabled={!!g.scale_up_blocked || busy} onClick={() => setAsking("size")}>Double it…</button>{g.scale_up_blocked && <span className="small muted" style={{ flex: 1 }}>{g.scale_up_blocked}</span>}</div></>}
      {!asking && <Failed text={error} />}
      {asking === "live" && <TypeToConfirm danger title="Trade with real money?" phrase="TRADE REAL MONEY" button="Switch to live" error={error} onClose={close} onConfirm={(confirm) => run(async () => { await api.post("/mode", { mode: "live", confirm, passkey: await checkPasskey() }); await reload(); })}>
        <p>The engine will place real orders in your tastytrade account, with positions of up to {usd(g.live_cap?.usd ?? 750, 0)} each. You can lose money. Your passkey is asked for once more.</p>{g.trial.active && <p>This ends the mock trial.</p>}</TypeToConfirm>}
      {asking === "size" && g.live_cap && <TypeToConfirm danger title={`Allow positions of up to ${usd(g.live_cap.usd * 2, 0)}?`} phrase="DOUBLE" button="Double the size" error={error} onClose={close} onConfirm={(confirm) => go("/scale-up", { confirm })}><p>Gains and losses both become about twice as large. The limit of 25% of the account in one stock still applies.</p></TypeToConfirm>}
    </section>
  );
}

function TrialPanel({ g, mode, reload }: { g: Gates; mode: Mode; reload: () => Promise<void> }) {
  const [ending, setEnding] = useState(false);
  const { error, busy, run } = useAction();
  const t = g.trial;
  const first = g.gates.find((x) => x.gate <= 3 && !x.passed);
  const late = !!useStatus().status?.delay_s;
  return (
    <section className="panel"><h2>Mock trial</h2>
      {t.active ? <><p><b>{t.days} of {t.needed}</b> trading days, since {day(t.start!)}. Settings are locked until it ends.</p><Progress label="Trading days of the mock trial" done={Math.min(t.days, t.needed) / t.needed} />
        <div className="row"><button className="btn" onClick={() => setEnding(true)}>End the trial early…</button></div></>
        : <><p className="muted">Runs one fixed setup on live prices for {t.needed} trading days, with every setting locked. You do not need it to use Test or Mock; it is the last check before real money.</p>
          {first && <p>Opens after gates 1 to 3. Next is gate {first.gate}, {first.title.toLowerCase()}.</p>}
          {late && <p>It also needs live prices from a tastytrade account. The late prices of Mock cannot prove that live trading works.</p>}
          <div className="row"><button className="btn" disabled={busy || mode === "live" || !!first || late} onClick={() => void run(async () => { await api.post("/trial/start"); await reload(); })}>Start the mock trial</button></div></>}
      {!ending && <Failed text={error} />}
      {ending && <TypeToConfirm title="End the mock trial?" phrase="END TRIAL" button="End trial" error={error} onClose={() => setEnding(false)} onConfirm={(confirm) => run(async () => { await api.post("/trial/end", { confirm }); await reload(); })}><p>The {count(t.days, "day")} so far will not count. A new trial starts from zero.</p></TypeToConfirm>}
    </section>
  );
}

function GateList({ gates, looks, reload }: { gates: Gate[]; looks: Look[]; reload: () => Promise<void> }) {
  const { error, busy, run } = useAction();
  return (
    <section className="panel"><div className="panel-head"><h2>Gates</h2><span className="tag">{gates.filter((x) => x.passed).length} of {gates.length} passed</span></div><Failed text={error} />
      <ol className="gates">{gates.map((x) => (
        <li key={x.gate} className={x.passed ? "passed" : x.at ? "failed" : ""}><span className="gate-mark">{x.gate}</span>
          <div className="gate-main"><b>{x.title}</b><p className="muted">{x.needs}</p>
            {x.checks.length > 0 && <ul className="check-list small">{x.checks.map((c) => <li key={c.name}><Icon name={c.ok ? "ok" : "no"} color={c.ok ? "var(--good-mark)" : "var(--bad-mark)"} /><span>{c.name}: <span className="muted">{c.detail}</span></span></li>)}</ul>}
            {x.gate === 2 && looks.length > 0 && <div className="small"><b>Every time it was run</b><ul>{looks.map((l) => <li key={l.at} className="muted">{when(l.at)}: {l.passed ? "passed" : "not passed"}, {signed(l.net)} in {count(l.trades, "trade")} on the unseen days {day(l.from, false)} to {day(l.to)}</li>)}</ul></div>}</div>
          <div className="gate-side">{(x.passed || x.at) && <span className={`tag ${x.passed ? "good" : "bad"}`}><Icon name={x.passed ? "ok" : "no"} size={12} />{x.passed ? "Passed" : "Not passed"}</span>}{[1, 3, 4, 5].includes(x.gate) && <button className="btn small" disabled={busy} onClick={() => void run(async () => { await api.post(`/gates/${x.gate}/check`); await reload(); })}>Check now</button>}
            {x.gate === 2 && <span className="small muted">Command line: yaniv gate 2</span>}{x.gate === 6 && <span className="small muted">Use “Double it” above</span>}{x.at && <span className="tiny">Checked {when(x.at)}</span>}</div></li>))}</ol>
    </section>
  );
}

function WeightsPanel() {
  const { data, reload, error } = useData<Weights[]>("/weights");
  const act = useAction();
  if (!data) return <Loading error={error} />;
  const decide = (v: number, d: "approve" | "reject") => void act.run(async () => { await api.post(`/weights/${v}/${d}`); await reload(); });
  return (
    <section className="panel"><h2>Signal weights</h2><p className="muted">How strongly each signal counts for each stock. The <Link href="/coach">coach</Link> learns them from past prices together with your settings, and they start only when you approve its suggestion.</p>
      {data.find((w) => w.status === "active")?.metrics?.kind === "starting" && <Notice kind="warn">The active weights were set by hand as a starting point. They have not been fitted to real prices, so do not expect them to make money.</Notice>}
      <Failed text={act.error} />
      <div className="scroll"><table className="fold"><thead><tr><th>Version</th><th>Status</th><th>What we know</th><th className="n">Unseen days, current</th><th className="n">Unseen days, new</th><th /></tr></thead>
        <tbody>{data.map((w) => <tr key={w.version}><td className="nowrap" data-k="Version">{w.version}<br /><span className="tiny">{when(w.created_at)}</span></td><td data-k="Status">{w.status === "proposed" ? <b>Waiting for you</b> : w.status[0].toUpperCase() + w.status.slice(1)}</td>
          <td className="wide">{w.note}{w.trained_from && <><br /><span className="tiny">Fitted on {day(w.trained_from)} to {day(w.trained_to!)}{w.metrics?.source === "synthetic" && ", made-up prices"}</span></>}</td>
          <td className="n" data-k="Unseen days, current">{w.metrics?.current ? signed(w.metrics.current.net) : "–"}</td><td className="n" data-k="Unseen days, new">{w.metrics?.new ? signed(w.metrics.new.net) : "–"}</td>
          <td className="n">{w.status === "proposed" && <span className="row end"><button className="btn small" disabled={act.busy} onClick={() => decide(w.version, "reject")}>Reject</button><button className="btn small primary" disabled={act.busy} onClick={() => decide(w.version, "approve")}>Approve</button></span>}</td></tr>)}</tbody></table></div>
    </section>
  );
}

const LABELS: Record<string, string> = {
  commission_per_share: "Commission per share", commission_min: "Minimum commission", clearing_per_share: "Clearing per share", data_monthly: "Live data a month",
  sec_per_million: "SEC fee per $1 million sold", finra_per_share: "FINRA fee per share sold", finra_max: "FINRA fee, highest", server_monthly: "Server a month", database_monthly: "Database a month", interface_monthly: "Interface a month",
  storage_monthly: "Storage a month", server_hourly: "Server an hour", storage_gb_monthly: "Storage per GB a month",
};

const hasBlank = (x: unknown): boolean => (typeof x === "number" ? Number.isNaN(x) : !!x && typeof x === "object" && Object.values(x).some(hasBlank));

function FeesPanel() {
  const { data, reload, error } = useData<{ doc: Fees; versions: { version: number; applies_from: string }[] }>("/fees");
  const [doc, setDoc] = useState<Fees | null>(null);
  const [from, setFrom] = useState("");
  const [done, setDone] = useState(false);
  const act = useAction();
  useEffect(() => { if (data) { setDoc(data.doc); setFrom(nyDay(Date.now() / 1000)); } }, [data]);
  const here = !!doc;
  useEffect(() => { if (here && window.location.hash === "#fees") document.getElementById("fees")?.scrollIntoView(); }, [here]);
  if (!data || !doc) return <Loading error={error} />;
  const edit = (f: (d: Fees) => void) => { const d = structuredClone(doc); f(d); setDoc(d); setDone(false); };
  const box = (label: string, value: number, on: (v: number) => void) => <label className="field" key={label}><span>{label}</span><input type="number" min={0} step="any" defaultValue={value} onChange={(e) => { on(e.target.valueAsNumber); }} /></label>;
  const coming = data.versions.filter((v) => v.applies_from > nyDay(Date.now() / 1000));
  const blank = hasBlank(doc);
  const dirty = JSON.stringify(doc) !== JSON.stringify(data.doc);
  return (
    <section id="fees" className="panel" key={data.versions[0]?.version}><div className="panel-head"><h2>Fees and service prices</h2><span className="tag">Applies from {day(data.doc.applies_from)}</span></div>
      <p className="muted">In dollars. Old tests keep the prices they were run with.</p>
      <h3>Trading and tax</h3>
      <div className="fields"><label className="field"><span>Broker for trading costs</span><select value={doc.active_broker} onChange={(e) => edit((d) => { d.active_broker = e.target.value; })}>{Object.entries(doc.brokers).map(([k, b]) => <option key={k} value={k}>{b.label}</option>)}</select></label>
        {box("Assumed slippage per share", doc.slippage_per_share, (v) => edit((d) => { d.slippage_per_share = v; }))}{box("Tax on profit, %", doc.tax_pct, (v) => edit((d) => { d.tax_pct = v; }))}
        {Object.entries(doc.regulatory).map(([k, v]) => box(LABELS[k] ?? k, v, (x) => edit((d) => { d.regulatory[k] = x; })))}</div>
      <h3>Running the system</h3>
      <div className="fields">{Object.entries(doc.hosting).map(([k, v]) => box(LABELS[k] ?? k, v, (x) => edit((d) => { d.hosting[k] = x; })))}</div>
      <details><summary>Prices of each broker</summary><div className="stack">{Object.entries(doc.brokers).map(([k, b]) => <div className="stack tight" key={k}><h3>{b.label}</h3><div className="fields">{Object.entries(b).filter(([, v]) => typeof v === "number").map(([f, v]) => box(LABELS[f] ?? f, v as number, (x) => edit((d) => { (d.brokers[k] as Record<string, unknown>)[f] = x; })))}</div></div>)}</div></details>
      {coming.length > 0 && <Notice>Saved and waiting: {coming.map((v) => `version ${v.version} from ${day(v.applies_from)}`).join(", ")}. Until then the prices above apply.</Notice>}
      <Failed text={act.error} />
      <div className="form-row rule"><label className="field"><span>Applies from</span><input type="date" required min={data.doc.applies_from} value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <button className="btn primary" disabled={act.busy || !dirty || blank || !from} onClick={() => void act.run(async () => { await api.put("/fees", { doc, applies_from: from }); await reload(); setDone(true); })}>Save prices</button>{blank ? <span className="muted">Fill in every price first.</span> : done && !dirty && <span className="muted" role="status">Saved</span>}</div>
    </section>
  );
}

function FeedChecks() {
  const { data } = useData<{ day: string; symbol: string; coverage: number | null; missing_minutes: number | null; flow: number | null }[]>("/feed-checks");
  const days = [...new Set(data?.map((r) => r.day))].slice(0, 8);
  return <section className="panel"><h2>Is the live feed complete?</h2><p className="muted">Every evening, the day’s live volume and order flow are compared with Alpaca’s record. Order flow of 1× means the live signals are as strong as in the tests.</p>
    {days.length ? <table><thead><tr><th>Day</th><th>Lowest coverage</th><th className="n">Missing minutes</th><th className="n">Order flow</th></tr></thead><tbody>{days.map((d) => {
      const rows = data!.filter((r) => r.day === d && r.coverage !== null), worst = rows.reduce((a, b) => (b.coverage! < a.coverage! ? b : a), rows[0]);
      const flows = rows.flatMap((r) => (r.flow === null ? [] : [r.flow]));
      return <tr key={d}><td>{day(d)}</td><td>{worst ? `${worst.symbol}, ${pct(worst.coverage! * 100, 0)}` : "–"}</td><td className="n">{num(rows.reduce((n, r) => n + (r.missing_minutes ?? 0), 0))}</td><td className="n">{flows.length ? `${num(Math.min(...flows), 2)}× to ${num(Math.max(...flows), 2)}×` : "–"}</td></tr>;
    })}</tbody></table> : <p className="muted">No checks yet. They need live prices and an Alpaca key.</p>}</section>;
}

const sentence = (s: string) => s[0].toUpperCase() + s.slice(1);
type Entry = { id: number; at: string; who: string; action: string; detail: Record<string, unknown> | null };
const WHO: Record<string, string> = { owner: "you", engine: "the engine", "command line": "the command line", unknown: "someone who was not let in" };
const WORDS: Record<string, string> = {
  stock: "", symbol: "", title: "", name: "", day: "", end_day: "to", time: "at", version: "version", settings_version: "settings version", instructions_version: "instructions version", weights_version: "weights version",
  applies_from: "from", start: "from", new_limit: "new limit $", mode: "in", why: "", note: "", test: "test", times: "times:", trades: "trades:", net: "result $",
};

/** What exactly was changed, from the details the engine wrote down. */
function details(d: Entry["detail"]): string[] {
  if (!d) return [];
  const out = ((d.changes as Change[] | undefined) ?? []).map((c) => `${c.capability}${c.stock ? ` for ${c.stock}` : ""}, ${c.setting.toLowerCase()}: ${c.from} → ${c.to}`);
  if (Array.isArray(d.checks)) out.push(...(d.checks as Gate["checks"]).filter((c) => !c.ok).map((c) => `${c.name}: ${c.detail}`));
  const short = Object.entries(WORDS).filter(([k]) => d[k] !== undefined && d[k] !== null && d[k] !== "").map(([k, w]) => `${w} ${k === "mode" ? modeName(String(d[k])) : d[k]}`.replace("$ ", "$").trim());
  if (typeof d.from === "number") short.push(`version ${d.from} → ${d.to}`);
  else if (d.from) short.push(`days ${d.from} to ${d.to}`);
  if (short.length) out.unshift(short.join(", "));
  return out;
}

function Audit() {
  const { data, reload } = useData<Entry[]>("/audit", 30_000);
  useEffect(() => {
    const again = () => void reload();
    window.addEventListener(CHANGED, again);
    return () => window.removeEventListener(CHANGED, again);
  }, [reload]);
  return <section className="panel log-panel"><h2>Change log</h2>{data?.length ? <ol className="log audit">{data.map((a) => {
    const more = details(a.detail);
    return <li key={a.id}><time>{when(a.at)}</time><span>{sentence(a.action.replace("paper trial", "mock trial"))} <span className="muted">by {WHO[a.who] ?? a.who}</span>
      {more.slice(0, 3).map((x, i) => <span key={i} className="small muted" style={{ display: "block", overflowWrap: "anywhere" }}>{x}</span>)}
      {more.length > 3 && <details className="small muted"><summary>{more.length - 3} more</summary>{more.slice(3).map((x, i) => <span key={i} style={{ display: "block", overflowWrap: "anywhere" }}>{x}</span>)}</details>}</span></li>;
  })}</ol> : <p className="muted">Nothing yet.</p>}</section>;
}

type LookKey = { on: boolean; ends: number | null; used: number | null };
/** A key with which Claude can look at everything here and change nothing. */
function Helper() {
  const { data, error, reload } = useData<LookKey>("/auth/look-key", 60_000);
  const act = useAction();
  const [key, setKey] = useState("");
  const [copied, setCopied] = useState(false);
  if (!data) return error ? null : <Loading />; // an older engine does not have it
  const make = () => void act.run(async () => { setKey((await api.post<{ key: string }>("/auth/look-key", { passkey: await checkPasskey() })).key); setCopied(false); await reload(); });
  const end = () => void act.run(async () => { await api.del("/auth/look-key"); setKey(""); await reload(); });
  return <section className="panel" aria-label="Access for Claude"><div className="panel-head"><h2>Access for Claude</h2><span className={`tag ${data.on ? "good" : ""}`}>{data.on ? "On" : "Off"}</span></div>
    <p className="muted">With this key, Claude can look for problems by itself: it sees the status, errors, trades, tests and what was learned. It cannot trade, change a setting or see your other keys.</p>
    {data.on && <p>Works until {when(new Date(data.ends! * 1000).toISOString())}. {data.used ? `Last used ${when(new Date(data.used * 1000).toISOString())}.` : "Not used since the engine started."}</p>}
    {key && <><label className="field"><span>The key, shown only this once</span><input type="text" readOnly value={key} onFocus={(e) => e.target.select()} /></label>
      <Notice kind="warn">Paste it only into the secure form that Claude opens, not into the chat.</Notice></>}
    <Failed text={act.error} />
    <div className="row">{key && <button className="btn primary" onClick={() => void act.run(async () => { await navigator.clipboard.writeText(key); setCopied(true); })}>{copied ? "Copied" : "Copy the key"}</button>}
      <button className={`btn ${data.on ? "" : "primary"}`} disabled={act.busy} onClick={make}>{data.on ? "Make a new key" : "Give Claude read access"}</button>
      {data.on && <button className="btn" disabled={act.busy} onClick={end}>Turn off</button>}</div></section>;
}

type Passkey = { id: string; name: string; created_at: string };
function Account() {
  const { data: auth } = useData<{ login_needed: boolean }>("/auth/status");
  const { data: keys, reload } = useData<Passkey[]>(auth?.login_needed ? "/auth/passkeys" : null);
  const act = useAction();
  const [ready, setReady] = useState<Awaited<ReturnType<typeof passkeyOptions>> | null>(null);
  const [removing, setRemoving] = useState<Passkey | null>(null);
  const [said, say] = useState("");
  if (!auth?.login_needed) return null;
  const add = () => void act.run(async () => { say(""); setReady(await passkeyOptions("")); });
  const create = () => void act.run(async () => { setToken(await createPasskey(ready!, "", `Added ${new Date().toLocaleDateString("en-GB")}`)); setReady(null); await reload(); say("Added"); });
  return <section className="panel"><h2>Sign-in</h2><p className="muted">Keep a second passkey, for example on your phone, so losing one device does not lock you out. If you lose a device, remove its passkey here.</p>
    {keys && <table><thead><tr><th>Passkey</th><th>Added</th><th /></tr></thead><tbody>{keys.map((k) => <tr key={k.id}><td>{k.name}</td><td>{when(k.created_at)}</td><td className="n">{keys.length > 1 && <button className="link small" disabled={act.busy} onClick={() => setRemoving(k)}>Remove</button>}</td></tr>)}</tbody></table>}
    {keys?.length === 1 && <Notice kind="warn">You have only one passkey. If you lose this device, you can get back in only with a recovery code set in Fly. Adding your phone now takes a minute.</Notice>}
    {!removing && <Failed text={act.error} />}
    <div className="row">{ready ? <button className="btn primary" disabled={act.busy} onClick={create}>Create the new passkey</button> : <button className="btn" disabled={act.busy} onClick={add}>Add another passkey</button>}
      <button className="btn" onClick={() => setToken("")}>Sign out</button><button className="btn" disabled={act.busy} onClick={() => void act.run(async () => { await api.post("/auth/sign-out-everywhere"); setToken(""); })}>Sign out on every device</button>{said && <span className="muted" role="status">{said}</span>}</div>
    {ready && <p className="small muted">Confirmed. Now create the new passkey on the device you want to add.</p>}
    {removing && <Confirm title="Remove this passkey?" button="Remove with my passkey" error={act.error} onClose={() => { setRemoving(null); act.setError(""); }} onConfirm={() => act.run(async () => {
      setToken((await api.post<{ token: string }>(`/auth/passkeys/${encodeURIComponent(removing.id)}/remove`, { passkey: await checkPasskey() })).token); await reload(); say("Removed"); })}>
      <p>“{removing.name}” can no longer sign in, and every other device is signed out. Confirm with a passkey that you keep.</p></Confirm>}</section>;
}
