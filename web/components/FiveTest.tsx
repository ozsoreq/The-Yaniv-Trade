"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { CapabilityEditor, changed } from "@/components/CapabilityEditor";
import { DayPicker } from "@/components/DayPicker";
import { PriceLoading, unlocks } from "@/components/PriceLoading";
import { Facts, MODE_NAME, type RiskMode, type RiskModes } from "@/components/RiskModes";
import { Confirm, Dialog, Failed, Head, Icon, Loading, Progress, Seg } from "@/components/ui";
import { api } from "@/lib/api";
import { count, dayRange, isMadeUp, signed, testName, tone } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import type { Capabilities, RunRow, SettingsDoc, TestOptions } from "@/lib/types";

type Kind = "replay" | "follow" | "compare";
const SPEEDS: [string, string][] = [["1", "1×"], ["5", "5×"], ["15", "15×"], ["60", "60×"], ["0", "Maximum"]];

/** The newest trading days; five make a week. */
const QUICK: [number, string][] = [[1, "Newest day"], [5, "Last week"], [10, "Last 2 weeks"], [20, "Last 4 weeks"]];

const noPrices = ({ history: h }: TestOptions) =>
  h?.loading ? `Real prices are loading. ${unlocks(h)}`
    : h?.on ? "Not enough stored prices yet. The engine loads them by itself, and this page shows when it starts."
    : "No stored prices yet. Add your Alpaca keys to the engine’s secrets, and it loads real past prices by itself.";

/** The older five-minute trades, minute by minute on stored days. */
export function FiveTest({ tabs }: { tabs: ReactNode }) {
  const router = useRouter();
  const { data: o, error } = useData<TestOptions>("/tests/options", 15_000);
  const { data: caps } = useData<Capabilities>("/capabilities");
  const { data: modes } = useData<RiskModes>("/modes", 15_000);
  const { data: runs, reload } = useData<RunRow[]>("/tests", 5000);
  const [kind, setKind] = useState<Kind>("replay");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [speed, setSpeed] = useState("60");
  const [symbols, setSymbols] = useState<string[]>([]);
  const [money, setMoney] = useState("10000");
  const [doubled, setDoubled] = useState(false);
  const [a, setA] = useState<SettingsDoc | null>(null);
  const [b, setB] = useState<SettingsDoc | null>(null);
  const [picked, setPicked] = useState<{ a?: RiskMode; b?: RiskMode }>({});
  const [editing, setEditing] = useState<"a" | "b" | null>(null);
  const start = useAction();
  const remove = useAction();
  const [deleting, setDeleting] = useState<RunRow | null>(null);
  useEffect(() => { if (caps) { setA((x) => x ?? caps.doc); setB((x) => x ?? caps.doc); setSymbols((x) => (x.length ? x : caps.symbols)); } }, [caps]);
  useEffect(() => { const d = o?.days.at(-1); if (d) { setFrom((x) => x || d); setTo((x) => x || d); } }, [o]);
  const chosen = useMemo(() => o?.days.filter((d) => d >= from && d <= (to || from)) ?? [], [o, from, to]);
  if (!o || !caps || !a || !b) return <Loading error={error} />;
  const nA = changed(caps.doc, a, caps.meta, caps.symbols), nB = changed(caps.doc, b, caps.meta, caps.symbols);
  const past = kind !== "follow";
  const canPick = modes?.next !== undefined; // an older engine cannot test a mode
  const mode = (which: "a" | "b"): RiskMode => (canPick ? picked[which] ?? modes!.current : "custom");
  const side = (which: "a" | "b") => (mode(which) === "custom" ? { settings: which === "a" ? a : b } : { risk_mode: mode(which) });
  const named = (which: "a" | "b") => (mode("a") !== mode("b") ? MODE_NAME[mode(which)] : `Setup ${which.toUpperCase()}`);
  const untrained = !modes?.set && (mode("a") !== "custom" || (kind === "compare" && mode("b") !== "custom"));
  const same = mode("a") === mode("b") && (mode("a") !== "custom" || JSON.stringify(a) === JSON.stringify(b));
  const last = o.days.at(-1) ?? "";
  const go = () => start.run(async () => {
    const r = await api.post<{ id: string }>("/tests", {
      kind, ...(past ? { from, to: to || from } : {}), speed: Number(speed), symbols, start_money: Number(money), double_costs: doubled, ...side("a"),
      ...(kind === "compare" ? { variants: [{ label: named("a"), ...side("a") }, { label: named("b"), ...side("b") }] } : {}),
    });
    router.push(`/test/${r.id}`);
  });
  const why = past && !o.days.length ? noPrices(o)
    : past && !chosen.length ? "No stored prices on those days." : !past && !o.live_prices ? "Prices of today are not arriving. This works while Mock is running, on a US trading day."
    : !symbols.length ? "Choose at least one stock." : untrained ? "The model is still in its first training. Low risk and High risk can be tested when it is done."
    : kind === "compare" && same ? "Both setups are the same. Change one of them." : "";
  const setup = (n: number, which: "a" | "b", label: string) => <div className="field"><span>{label}</span>
    {canPick && <Seg label={label} value={mode(which)} onChange={(v) => setPicked({ ...picked, [which]: v })} options={[["low", MODE_NAME.low], ["high", MODE_NAME.high], ["custom", MODE_NAME.custom]]} />}
    <div className="setup">{mode(which) !== "custom" ? <><span className="muted">{modes!.set ? `Chosen by the model, training ${modes!.set.version}` : "Not trained yet"}</span>{modes!.set && <button className="btn small" type="button" onClick={() => setEditing(which)}>See values</button>}</>
      : <><span className="muted">{n ? `${count(n, "difference")} from your saved settings` : "Same as your saved settings"}</span><button className="btn small" type="button" onClick={() => setEditing(which)}>Change checkboxes</button></>}</div></div>;
  const drilled = o.drills.filter((d) => o.drill_state[d.key]?.passed).length;
  return (
    <>
      <Head title="Test">The whole app with pretend money. No order ever leaves the system, and nothing here changes mock or live trading.</Head>
      {tabs}
      {o.history && <PriceLoading h={o.history} />}
      <form className="panel" onSubmit={(e) => { e.preventDefault(); if (!why) void go(); }}>
        <Seg label="Kind of test" value={kind} onChange={setKind} options={[["replay", "Replay past days"], ["follow", "Follow today’s market"], ["compare", "Compare two setups"]]} />
        {past && o.days.length > 1 && <div className="row quick" role="group" aria-label="Quick choice of days">{QUICK.filter(([n]) => n < o.days.length).map(([n, text]) => <button key={n} type="button" className="btn small" aria-pressed={from === o.days.at(-n) && to === last} onClick={() => { setFrom(o.days.at(-n)!); setTo(last); }}>{text}</button>)}
          <button type="button" className="btn small" aria-pressed={from === o.days[0] && to === last} onClick={() => { setFrom(o.days[0]); setTo(last); }}>All {o.days.length} days</button></div>}
        <div className="test-form">
          {past && <DayPicker label="First day" value={from} days={o.days} range={[from, to]} hint="Only days with stored prices can be chosen." onChange={(d) => { setFrom(d); if (d > to) setTo(d); }} />}
          {past && <DayPicker label="Last day" value={to} days={o.days.filter((d) => d >= from)} range={[from, to]} hint="Only days with stored prices, from the first day on." onChange={setTo} />}
          <label className="field"><span>Pretend starting money, $</span><input type="number" min={500} max={1000000} step={500} required value={money} onChange={(e) => setMoney(e.target.value)} /></label>
          <div className="field"><span>Trading costs</span><Seg label="Trading costs" value={doubled ? "2" : "1"} onChange={(v) => setDoubled(v === "2")} options={[["1", "Normal"], ["2", "Doubled"]]} /></div>
          {kind === "replay" && <div className="field"><span>Speed</span><Seg label="Speed" value={speed} onChange={setSpeed} options={SPEEDS} /></div>}
        </div>
        <div className="field"><span>Stocks</span><div className="chips">{caps.symbols.map((s) => <label key={s}><input type="checkbox" checked={symbols.includes(s)} onChange={(e) => setSymbols(e.target.checked ? caps.symbols.filter((x) => x === s || symbols.includes(x)) : symbols.filter((x) => x !== s))} />{s}</label>)}</div></div>
        {kind === "compare" ? <div className="cols setups">{setup(nA, "a", "Setup A")}{setup(nB, "b", "Setup B")}</div> : setup(nA, "a", "Settings for this test")}
        <Failed text={start.error} />
        <div className="start rule"><button className="btn primary big" disabled={!!why || start.busy}><Icon name="play" />Start test</button>
          <div className="small muted">{why ? <p>{why}</p> : past && <p>{count(chosen.length, "stored trading day")} chosen.{o.days.length > 0 && ` Prices are stored from ${dayRange(o.days[0], o.days.at(-1)!)}.`}</p>}
            {past && chosen.some((d) => isMadeUp(o.sources[d])) && <p className="made-up"><Icon name="warn" size={14} />These prices are made up. They show how the app works, and say nothing about whether the strategy makes money.</p>}</div></div>
      </form>
      <section className="panel"><h2>Earlier tests</h2>
        {!runs?.length ? <p className="muted">None yet.</p> : <div className="scroll"><table className="fold three">
          <thead><tr><th>Test</th><th>Status</th><th className="n">Trades</th><th className="n">After costs</th><th /></tr></thead>
          <tbody>{runs.map((r) => {
            const parts = r.summary ? [{ label: "", summary: r.summary }] : r.variants;
            return <tr key={r.id}><td><Link href={`/test/${r.id}`} className="strong">{testName(r.kind, r.days, r.label)}</Link><br /><span className="tiny">{new Date(`${r.created_at.slice(0, 19)}Z`).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}{r.risk_mode && `, ${MODE_NAME[r.risk_mode].toLowerCase()}`}{isMadeUp(r.source) && ", made-up prices"}</span></td>
              <td data-k="Status">{r.status === "running" ? <span className="tag test"><i className="pulse" aria-hidden />Running</span> : r.status[0].toUpperCase() + r.status.slice(1)}</td><td className="n" data-k={parts.length ? "Trades" : undefined}>{parts.map((p) => <div key={p.label}>{p.summary.trades}</div>)}</td>
              <td className="n" data-k={parts.length ? "After costs" : undefined}>{parts.map((p) => <div key={p.label}>{p.label && <span className="muted">{p.label} </span>}<span className={`strong ${tone(p.summary.net)}`}>{signed(p.summary.net)}</span></div>)}</td>
              <td className="n corner">{r.status !== "running" && <button className="link small" disabled={remove.busy} onClick={() => setDeleting(r)}>Delete</button>}</td></tr>;
          })}</tbody></table></div>}</section>
      <section className="panel"><div className="panel-head"><h2>Practice emergencies</h2><span className="tag">{drilled} of {o.drills.length} passed</span></div>
        <p className="muted">Start a replay, then press one of these on its page to watch the safety limits work. Gate 3 needs all nine to pass.</p>
        <Progress label="Practice emergencies passed" done={drilled / o.drills.length} marks={o.drills.length - 1} />
        <ul className="drills">{o.drills.map((d) => { const s = o.drill_state[d.key]; return <li key={d.key}><Icon name={s ? (s.passed ? "ok" : "no") : "wait"} color={s ? (s.passed ? "var(--good-mark)" : "var(--bad-mark)") : "var(--ink-3)"} /><span><b>{d.label}</b>{s && <span className="muted">, {s.passed ? "passed" : "failed"}</span>}<br /><span className="small muted">{d.expects}</span></span></li>; })}</ul></section>
      {deleting && <Confirm title="Delete this test?" button="Delete" error={remove.error} onClose={() => setDeleting(null)} onConfirm={() => remove.run(async () => { await api.del(`/tests/${deleting.id}`); await reload(); })}><p>“{testName(deleting.kind, deleting.days, deleting.label)}” and its results are removed for good.</p></Confirm>}
      {editing && <Dialog big title={`${kind === "compare" ? (editing === "a" ? "Setup A" : "Setup B") : "Settings for this test"}`} onClose={() => setEditing(null)}>
        {mode(editing) !== "custom" && modes?.set ? <Facts found={modes.set.modes[mode(editing) as "low" | "high"]} /> : <><p className="muted">Changes here belong to this test only.</p>
        <button type="button" className="link" onClick={() => (editing === "a" ? setA : setB)(caps.doc)}>Start again from the saved settings</button>
        <CapabilityEditor doc={editing === "a" ? a : b} onChange={editing === "a" ? setA : setB} meta={caps.meta} symbols={caps.symbols} /></>}</Dialog>}
    </>
  );
}
