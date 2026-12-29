"use client";

import { type ReactNode, useState } from "react";
import { api } from "@/lib/api";
import { count, day, num, signed } from "@/lib/format";
import { useAction } from "@/lib/hooks";
import { Failed, Icon, Notice, Progress } from "./ui";

export type RiskMode = "low" | "high" | "custom";
type Result = { trades: number; net: number; days: number; per_day: number; worst_day: number; winning_days: number };
type Found = { facts: { label: string; value: string }[]; learned: Result; checked: Result };
type Span = { from: string; to: string; days: number };
export type RiskModes = {
  running: boolean; error: string | null; waits_for: { stored?: number; needs?: number } | null; step?: string; done?: number; total?: number; minutes_left?: number;
  current: RiskMode; used_set: number | null;
  set: { version: number; learn: Span; check: Span; source: string; goal: number; examples: number; modes: Record<"low" | "high", Found> } | null;
};

const ABOUT: Record<RiskMode, [string, string]> = {
  low: ["Low risk", "Half the money in each trade. The model picked the settings that avoid bad days."],
  high: ["High risk", "Full-size trades. The model picked the settings that made the most, with bigger swings."],
  custom: ["Custom", "You set every value yourself."],
};

/** Three ways to set up the trader. The first two are filled in by the trained model. */
export function RiskPicker({ m, shown, onShow, onUsed, locked, live, unsaved }: { m: RiskModes; shown: RiskMode; onShow: (r: RiskMode) => void; onUsed: () => Promise<void>; locked: boolean; live: boolean; unsaved: boolean }) {
  const act = useAction();
  const [done, setDone] = useState(false);
  const found = shown !== "custom" ? m.set?.modes[shown] : null;
  const newer = !!m.set && m.used_set !== null && m.set.version !== m.used_set;
  const inUse = shown === m.current && !newer;
  const show = (r: RiskMode) => { setDone(false); act.setError(""); onShow(r); };
  const use = () => act.run(async () => { await api.post(`/modes/${shown}`, { version: m.set!.version }); setDone(true); await onUsed(); });
  return (
    <>
      <div className="modes" role="group" aria-label="Risk">{(["low", "high", "custom"] as const).map((r) => (
        <button key={r} type="button" className="mode-card" aria-pressed={shown === r} onClick={() => show(r)}>
          <span className="mode-top"><b>{ABOUT[r][0]}</b>{m.current === r && <span className="tag good"><Icon name="ok" size={12} />In use</span>}</span><span className="muted">{ABOUT[r][1]}</span></button>))}</div>
      <Training m={m} />
      {shown !== "custom" && (found ? <section className="panel"><div className="panel-head"><h2>{ABOUT[shown][0]}, as the model chose it</h2><span className="tag">Training {m.set!.version}</span></div>
        {m.set!.source === "synthetic" && <Notice kind="warn">This was trained on made-up prices. It says nothing about real trading.</Notice>}
        <dl className="facts">{found.facts.map((f) => <div key={f.label}><dt>{f.label}</dt><dd>{f.value}</dd></div>)}</dl>
        <h3 className="rule">What it did on past days, after costs, with $10,000</h3>
        <div className="scroll"><table className="fold"><thead><tr><th>Days</th><th className="n">Result</th><th className="n">Trades a day</th><th className="n">Worst day</th><th className="n">Days with a profit</th></tr></thead><tbody>
          <Row label={`${count(m.set!.learn.days, "day")} it was tuned on`} s={m.set!.learn} r={found.learned} /><Row label={<b>{count(m.set!.check.days, "newer day")} it had not seen</b>} s={m.set!.check} r={found.checked} /></tbody></table></div>
        {found.checked.net <= 0 && <Notice kind="warn">It lost money on the days it had not seen. Use it in Mock to learn more, not as a reason to expect a profit.</Notice>}
        {found.checked.per_day < m.set!.goal && <p className="small muted">The goal is {m.set!.goal} trades a day. On the newest days the model found {num(found.checked.per_day, 1)} a day, even though its settings were picked for that goal.</p>}
        <p className="tiny">Trained on {num(m.set!.examples, 0)} examples. {m.set!.learn.days < 30 && "That is only a few days, so treat this as a first draft. "}It is trained again as more days come in, and you decide when to use the newer version. It never borrows money, sells short, trades outside regular hours or turns off the stop loss.</p>
        <Failed text={act.error} />
        {live && !inUse && <Notice kind="warn">Switch to mock first. New settings are tried with pretend money before real money.</Notice>}
        {unsaved && !inUse && <p className="small">Your unsaved custom changes will be dropped.</p>}
        <div className="row end">{inUse ? <span className="tag good"><Icon name="ok" size={12} />{done ? "Now in use, with its trained model" : "In use"}</span>
          : <button className="btn primary" disabled={act.busy || locked || live} onClick={() => void use()}>{newer && shown === m.current ? "Use the newer training" : `Use ${ABOUT[shown][0].toLowerCase()}`}</button>}</div>
      </section> : <Notice>The model chooses these values, and it has not finished its first training yet. Until then the settings under Custom are in use.</Notice>)}
      {shown === "custom" && m.current !== "custom" && <Notice>These are the {ABOUT[m.current][0].toLowerCase()} values. Change any of them and save, and you are on Custom. Until then nothing changes.</Notice>}
    </>
  );
}

const Row = ({ label, s, r }: { label: ReactNode; s: Span; r: Result }) => (
  <tr><td className="wide">{label}<br /><span className="tiny">{day(s.from, false)} to {day(s.to)}</span></td><td className="n" data-k="Result"><b>{signed(r.net)}</b></td><td className="n" data-k="Trades a day">{num(r.per_day, 1)}</td>
    <td className="n" data-k="Worst day">{signed(r.worst_day)}</td><td className="n" data-k="Days with a profit">{r.winning_days} of {r.days}</td></tr>
);

function Training({ m }: { m: RiskModes }) {
  if (m.running) return (
    <section className="panel" role="status"><div className="panel-head"><h2>Training the model</h2>{!!m.total && <span className="tag">{Math.floor((m.done! / m.total) * 100)}%</span>}</div>
      {!!m.total && <Progress label="Training" done={m.done! / m.total} />}
      <p className="muted">{m.step ?? "Getting ready"}.{m.minutes_left ? ` About ${m.minutes_left < 90 ? count(m.minutes_left, "minute") : `${num(m.minutes_left / 60, 1)} hours`} to go.` : ""} You can close this page. It pauses while Mock or Live is trading, and goes on where it stopped.</p></section>
  );
  if (m.error) return <Notice kind="warn">{m.error}</Notice>;
  if (m.set) return null;
  return <Notice>{m.waits_for?.needs ? `The first training starts by itself when ${m.waits_for.needs} days of prices are stored. There are ${m.waits_for.stored} now.` : "The first training starts in a moment."}</Notice>;
}
