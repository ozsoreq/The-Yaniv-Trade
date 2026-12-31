"use client";

import Link from "next/link";
import { use, useEffect, useMemo, useState, type ReactNode } from "react";
import { Analytics } from "@/components/Analytics";
import { CapabilityEditor } from "@/components/CapabilityEditor";
import { Changes } from "@/components/Changes";
import { Expenses } from "@/components/Expenses";
import { RunView } from "@/components/RunView";
import { useStatus, useTestBar } from "@/components/Shell";
import { TradeTable } from "@/components/Trades";
import { Dialog, Failed, Head, Icon, Loading, Notice, Pass, Progress, Seg, Tabs, TestFacts } from "@/components/ui";
import { api } from "@/lib/api";
import { count, day, isMadeUp, modeName, num, ny, pct, signed, testName, tone, usd } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import { useChannel } from "@/lib/socket";
import type { Capabilities, Change, DrillResult, Run, RunPart, SettingsDoc, TestOptions } from "@/lib/types";

const SPEEDS: [string, string][] = [["1", "1×"], ["5", "5×"], ["15", "15×"], ["60", "60×"], ["0", "Max"]];
const POSTS = (id: string, cmd: object) => api.post(`/tests/${id}/command`, cmd);

export default function TestRun({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data: run, error, reload } = useData<Run>(`/tests/${encodeURIComponent(id)}`);
  const ch = useChannel(run?.running ? `test:${id}` : null);
  useEffect(() => { if (ch.over || ch.gone) void reload(); }, [ch.over, ch.gone, reload]);
  const live = !!run?.running && !ch.over;
  const profit = live ? ch.view?.pnl ?? null : run?.result?.summary?.net ?? null;
  const killed = !!ch.view?.killed;
  const bar = useMemo(() => ({ profit, killed, running: live && run?.kind !== "compare", kill: () => POSTS(id, { cmd: "kill" }), rearm: () => POSTS(id, { cmd: "rearm" }) }), [profit, killed, live, run?.kind, id]);
  useTestBar(run ? bar : null);
  if (!run) return <Loading error={error} />;
  return live ? <><Top run={run} /><Running run={run} ch={ch} /></> : <Finished run={run} />;
}

/** The name of the test and what it is, above everything else. */
function Top({ run, actions }: { run: Run; actions?: ReactNode }) {
  return (
    <>
      <Head title={testName(run.kind, run.config.days, run.label)} back={["/test", "All tests"]} actions={actions}>
        {usd(run.config.start_money, 0)} pretend money, {run.config.stress > 1 ? "doubled" : "normal"} costs, {run.config.risk_mode && run.kind !== "compare" ? `${run.config.risk_mode} risk, ` : ""}{run.config.symbols.length === 10 ? "all ten stocks" : run.config.symbols.join(", ")}</Head>
      <Notice kind="warn">This is a test of the older five-minute trades, which lost money. For what Mock does now, choose “Day and night strategies” on the <Link href="/test">Test</Link> screen.</Notice>
      <TestFacts madeUp={isMadeUp(run.source)} />
      {run.config.seen_in_tuning && <Notice kind="warn">The model was trained on some of these days, so the result looks better than it should.</Notice>}
    </>
  );
}

function Running({ run, ch }: { run: Run; ch: ReturnType<typeof useChannel> }) {
  const { error, run: act } = useAction();
  const { data: o } = useData<TestOptions>("/tests/options");
  const send = (cmd: object) => void act(() => POSTS(run.id, cmd));
  const [speed, setSpeed] = useState<string | null>(null);
  useEffect(() => { setSpeed(null); }, [ch.speed]);
  const [drills, setDrills] = useState(false);
  const lost = ch.ready && !ch.connected;
  if (run.kind === "compare") return <section className="panel"><div className="empty" role="status"><h2>Comparing</h2><p>{ch.progress?.done ? `${ch.progress.done} of ${ch.progress.total} days done. ${run.config.variants.map((v, i) => `${v.label}: ${signed(ch.progress?.nets?.[i] ?? 0)}`).join(", ")}` : "Reading the first day…"}</p>
    <Progress label="Days compared" done={ch.progress?.total ? (ch.progress.done ?? 0) / ch.progress.total : 0} /><button className="btn" onClick={() => send({ cmd: "stop" })}>Stop</button></div></section>;
  const v = ch.view, d = ch.day;
  const done = v && d ? Math.min(100, ((v.ts - d.open_ts) / (d.close_ts - d.open_ts)) * 100) : 0;
  const days = run.config.days.length, nth = d ? Math.max(0, run.config.days.indexOf(d.day)) : 0;
  return (
    <>
      <section className="panel transport" aria-label="Controls of this test">
        <div className="transport-row">
          {run.kind === "replay" && <><button className="btn primary" onClick={() => send({ cmd: ch.paused ? "resume" : "pause" })}><Icon name={ch.paused ? "play" : "pause"} />{ch.paused ? "Continue" : "Pause"}</button>
            <Seg label="Speed" value={speed ?? String(ch.speed)} onChange={(s) => { setSpeed(s); send({ cmd: "speed", value: Number(s) }); }} options={SPEEDS} /></>}
          <p className="transport-time">{d && v ? <span>{days > 1 && `Day ${nth + 1} of ${days}. `}{day(d.day, false)}, <b>{ny(v.ts)}</b> New York, {num(done)}% of the day</span> : ch.progress?.text ?? "Starting…"}</p>
          <button className="btn quiet" aria-expanded={drills} onClick={() => setDrills(!drills)}>Practice emergencies<Icon name="down" size={14} /></button>
          <button className="btn" onClick={() => send({ cmd: "stop" })}>End test and show results</button>
        </div>
        {drills && <div className="stack rule"><div className="row">{o?.drills.map((x) => <button key={x.key} className="btn small" title={x.expects} disabled={!v || !!ch.drill || !!ch.paused} onClick={() => send({ cmd: "drill", key: x.key })}>{x.label}</button>)}</div>
          <p className="small muted">{ch.drill ? `Running: ${ch.drill}. The result appears under “What happened”.` : "Each one takes seconds to a few minutes of market time. At 1× that is real time."}</p></div>}
        <Failed text={error} />
        <Progress label="How much of this test has run" done={(nth + done / 100) / days} marks={days - 1} />
      </section>
      {v?.halted && !v.killed && <Notice kind="bad">Trading has stopped for this day: {v.halted}.</Notice>}
      {v?.crashed && <Notice kind="bad">The test engine has crashed on purpose. The broker still holds the stop loss.</Notice>}
      {v && v.feed_silent_s >= 2 && <Notice kind="bad">No prices for {v.feed_silent_s} seconds. No new trades until they return.</Notice>}
      {v && !v.db_ok && <Notice kind="bad">The test database is down. No new trades until it is back.</Notice>}
      {lost && <Notice kind="warn">The connection to the engine dropped. Reconnecting… If only the connection failed, the test goes on. If the engine itself stopped, the test ends with what it had so far.</Notice>}
      <RunPerformance ch={ch} money={run.config.start_money} weights={run.config.weights_kind} />
      <RunView ch={ch} symbols={run.config.symbols} noPrices={ch.speed === 0} />
    </>
  );
}

/** The performance of a test while it runs. Trades opened by a practice emergency do not count, as in the results. */
function RunPerformance({ ch, money, weights }: { ch: ReturnType<typeof useChannel>; money: number; weights: string }) {
  const own = useMemo(() => ch.trades.filter((t) => t.setup !== "practice"), [ch.trades]);
  const open = ch.view ? ch.view.positions.filter((p) => p.setup !== "practice").reduce((s, p) => s + p.pnl, 0) : null;
  return <Analytics weights={weights} trades={own} startMoney={money} open={open} tools={<span className="tag">Pretend money, all days so far</span>} />;
}

/** Everything the engine saw, decided and did in this test, in one file to read or to send to Claude. */
function LogButton({ id }: { id: string }) {
  const { error, busy, run } = useAction();
  return <><button className="btn" disabled={busy} title="Every decision and trade of this test in one file. Send it to Claude to find out what to improve." onClick={() => void run(() => api.download(`/tests/${id}/log`, `test-${id}.txt`))}>{busy ? "Preparing…" : "Download log"}</button>
    {error && <span className="small down" role="alert">{error}</span>}</>;
}

type Tab = "overview" | "trades" | "skipped" | "expenses" | "setup";
function Finished({ run }: { run: Run }) {
  const { status } = useStatus();
  const [tab, setTab] = useState<Tab>("overview");
  const [variant, setVariant] = useState(0);
  const [copying, setCopying] = useState(false);
  const parts = run.result?.variants ?? (run.result?.summary ? [run.result as RunPart] : []);
  if (!parts.length) return <><Top run={run} actions={<LogButton id={run.id} />} /><Notice kind="bad">{run.result?.error ?? "This test ended before it had any results."}</Notice></>;
  const p = parts[variant] ?? parts[0];
  const two = parts.length > 1;
  return (
    <>
      <Top run={run} actions={<><LogButton id={run.id} /><button className="btn" onClick={() => setCopying(true)}>Copy settings to {modeName(status?.mode)}…</button></>} />
      {run.status === "stopped" && <Notice>This test was stopped early, so the last day is not complete.</Notice>}
      {two && <div className="cols"><Compare parts={parts} /><section className="panel"><h2>How the setups differ</h2>{run.differences.length ? <Changes list={run.differences} was={parts[0].label ?? "Setup A"} now={parts[1].label ?? "Setup B"} /> : <p className="muted">They do not differ.</p>}</section></div>}
      {two && <Seg label="Setup" value={String(variant)} onChange={(v) => setVariant(Number(v))} options={parts.map((x, i) => [String(i), x.label ?? `Setup ${i + 1}`])} />}
      <Tabs label="Part of the result" value={tab} onChange={setTab} options={[["overview", "Overview"], ["trades", `Trades (${p.trades.length})`], ["skipped", "Skipped signals"], ["expenses", "Expenses"], ["setup", "Checkboxes"]]} />
      {tab === "overview" && <Overview key={variant} p={p} weights={run.config.weights_kind} drills={run.result?.drills} />}
      {tab === "trades" && <section className="panel"><h2>Trades</h2><TradeTable trades={p.trades} dates={p.days.length > 1} /></section>}
      {tab === "skipped" && <section className="panel"><div className="panel-head"><h2>Signals that were skipped, and why</h2><span className="muted">{num(p.skipped.reduce((n, s) => n + s.count, 0))} in total</span></div>
        {p.skipped.length ? <table><thead><tr><th>Reason</th><th className="n">Times</th></tr></thead><tbody>{p.skipped.map((s) => <tr key={s.why}><td>{s.why[0].toUpperCase() + s.why.slice(1)}</td><td className="n">{num(s.count)}</td></tr>)}</tbody></table> : <p className="muted">None were skipped.</p>}</section>}
      {tab === "expenses" && <Expenses id={run.id} variant={two ? variant : undefined} key={variant} />}
      {tab === "setup" && <Used doc={two ? run.config.variants[variant].settings : run.config.settings} />}
      {copying && <CopyDialog id={run.id} variant={two ? variant : undefined} label={two ? p.label ?? "" : "this test"} onClose={() => setCopying(false)} />}
    </>
  );
}

/** The checkboxes a test was run with, to read only. */
function Used({ doc }: { doc: SettingsDoc }) {
  const { data, error } = useData<Capabilities>("/capabilities");
  if (!data) return <Loading error={error} />;
  return <><p className="muted">What this test was allowed to do. To use it again, copy the settings.</p><CapabilityEditor doc={doc} onChange={() => {}} meta={data.meta} symbols={data.symbols} locked /></>;
}

function Overview({ p, weights, drills }: { p: RunPart; weights: string; drills?: DrillResult[] }) {
  return (
    <>
      <Analytics weights={weights} trades={p.trades} startMoney={p.summary.start_money} empty="This test closed no trades. The Skipped signals tab shows why."
        tools={<span className="tag">{count(p.summary.trades, "trade")} in {count(p.summary.days, "day")}</span>}
        note={p.practice_trades > 0 ? `${count(p.practice_trades, "practice trade")} from the emergencies ${p.practice_trades === 1 ? "is" : "are"} not counted.` : undefined} />
      {drills && drills.length > 0 && <section className="panel"><h2>Practice emergencies</h2><ul className="check-list">{drills.map((d, i) => <li key={i}><Pass ok={d.ran ? d.passed : null} /><span><b>{d.label}.</b> {d.text}</span></li>)}</ul></section>}
      <section className="panel"><h2>Days</h2><div className="scroll"><table><thead><tr><th>Day</th><th className="n">Trades</th><th className="n">After costs</th><th>Stopped early</th></tr></thead>
        <tbody>{p.days.map((d) => <tr key={d.day}><td className="nowrap">{day(d.day, false)}</td><td className="n">{d.trades}</td><td className={`n strong ${tone(d.net)}`}>{signed(d.net)}</td><td>{d.halted ? d.halted[0].toUpperCase() + d.halted.slice(1) : <span className="muted">No</span>}</td></tr>)}</tbody></table></div></section>
    </>
  );
}

function Compare({ parts }: { parts: RunPart[] }) {
  const rows: [string, (p: RunPart) => string, ((p: RunPart) => string)?][] = [
    ["Profit after costs", (p) => signed(p.summary.net), (p) => tone(p.summary.net)], ["Before costs", (p) => signed(p.summary.gross)], ["Total costs", (p) => usd(p.summary.cost)], ["Trades", (p) => num(p.summary.trades)],
    ["Won", (p) => (p.summary.win_rate === null ? "–" : pct(p.summary.win_rate * 100, 0))], ["Largest drop", (p) => usd(p.summary.largest_drop)],
  ];
  const few = parts.some((p) => p.summary.trades < 100);
  return <section className="panel"><h2>Side by side</h2><table><thead><tr><th />{parts.map((p) => <th key={p.label} className="n">{p.label}</th>)}</tr></thead>
    <tbody>{rows.map(([k, f, c]) => <tr key={k}><td>{k}</td>{parts.map((p) => <td key={p.label} className={`n strong ${c?.(p) ?? ""}`}>{f(p)}</td>)}</tr>)}</tbody></table>
    {few && <p className="small muted">With fewer than 100 trades each, a difference like this can easily be luck.</p>}</section>;
}

function CopyDialog({ id, variant, label, onClose }: { id: string; variant?: number; label: string; onClose: () => void }) {
  const { status } = useStatus();
  const q = variant === undefined ? "" : `?variant=${variant}`;
  const { data, error } = useData<{ changes: Change[] }>(`/tests/${id}/copy${q}`);
  const { busy, error: failed, run } = useAction();
  const [typed, setTyped] = useState("");
  const [done, setDone] = useState(false);
  const mode = status?.mode ?? "paper";
  const stopOff = data?.changes.some((c) => c.capability === "Stop loss" && c.to === "off") && mode === "live";
  return (
    <Dialog title={`Copy the settings of ${label} to ${modeName(mode)}`} onClose={onClose}>
      {!data ? <Loading error={error} /> : done ? <Notice>Copied. New trades use these settings from now on.</Notice> : !data.changes.length ? <p>These are already your saved settings. There is nothing to copy.</p> : <>
        <p>This changes {count(data.changes.length, "setting")} that {mode === "live" ? <b>real trades</b> : "mock trades"} will use. Open trades keep their rules.</p><Changes list={data.changes} />
        {stopOff && <label className="field"><span>This turns off a stop loss. Type NO STOP LOSS to confirm</span><input type="text" value={typed} onChange={(e) => setTyped(e.target.value)} /></label>}
        <Failed text={failed} />
        <div className="row end"><button className={`btn ${mode === "live" ? "danger" : "primary"}`} disabled={busy} onClick={() => void run(async () => { await api.post(`/tests/${id}/copy`, { variant: variant ?? null, confirm: typed }); setDone(true); })}>Copy to {modeName(mode)}</button></div></>}
    </Dialog>
  );
}
