"use client";

import { type ReactNode, useState } from "react";
import { api } from "@/lib/api";
import { count, day, num, signed } from "@/lib/format";
import { useAction } from "@/lib/hooks";
import { Failed, Icon, Info, Notice, Progress } from "./ui";

export type RiskMode = "low" | "high" | "custom";
type Result = { trades: number; net: number; days: number; per_day: number; worst_day: number; winning_days: number };
type Found = { facts: { label: string; value: string }[]; learned: Result; checked: Result; /** Trades a day it aims for. Older engines have one goal for both modes. */ goal?: number };
type Span = { from: string; to: string; days: number };
export type RiskModes = {
  running: boolean; error: string | null; waits_for: { stored?: number; needs?: number; /** Days that still lack prices of newly added stocks. */ joining?: number } | null; step?: string; done?: number; total?: number; minutes_left?: number;
  /** A test is running, and the training waits for it. */ test_first?: boolean;
  current: RiskMode; used_set: number | null; /** Chosen before the training is done. An engine from before this existed does not send it. */ next?: "low" | "high" | null;
  set: { /** Trained with older rules for making a trade. */ outdated?: boolean; version: number; learn: Span; check: Span; source: string; goal: number; examples: number; /** How many versions of the model were compared. */ versions?: number; modes: Record<"low" | "high", Found> } | null;
};

export const MODE_NAME: Record<RiskMode, string> = { low: "Low risk", high: "High risk", custom: "Custom" };
const ABOUT: Record<RiskMode, [string, string]> = {
  low: ["Low risk", "Half the money in each trade. Only takes trades that should earn more than they cost, so it trades less."],
  high: ["High risk", "Full-size trades. Aims for about 100 trades in three days, with bigger swings."],
  custom: ["Custom", "You set every value yourself."],
};

/** Three ways to set up the trader. The first two are filled in by the trained model. */
export function RiskPicker({ m, shown, onShow, onUsed, locked, live, unsaved }: { m: RiskModes; shown: RiskMode; onShow: (r: RiskMode) => void; onUsed: () => Promise<void>; locked: boolean; live: boolean; unsaved: boolean }) {
  const act = useAction();
  const found = shown !== "custom" ? m.set?.modes[shown] : null;
  const newer = !!m.set && m.used_set !== null && m.set.version !== m.used_set;
  const inUse = shown === m.current && !newer;
  const name = ABOUT[shown][0].toLowerCase();
  const waits = !m.set && m.next != null && shown === m.next;
  const canChoose = shown !== "custom" && !inUse && !waits && (!!m.set || m.next !== undefined);
  const show = (r: RiskMode) => { act.setError(""); onShow(r); };
  const use = () => act.run(async () => { await api.post(`/modes/${shown}`, { version: m.set?.version ?? null }); await onUsed(); });
  const forget = () => act.run(async () => { await api.del("/modes/next"); await onUsed(); });
  return (
    <>
      <div className="modes" role="group" aria-label="Risk">{(["low", "high", "custom"] as const).map((r) => (
        <button key={r} type="button" className="mode-card" aria-pressed={shown === r} onClick={() => show(r)}>
          <span className="mode-top"><b>{ABOUT[r][0]}</b>{m.current === r && <span className="tag good"><Icon name="ok" size={12} />In use</span>}{m.current !== r && m.next === r && <span className="tag"><Icon name="wait" size={12} />Chosen</span>}</span><span className="muted">{ABOUT[r][1]}</span></button>))}</div>
      <Training m={m} />
      {shown !== "custom" && (found ? <section className="panel"><div className="panel-head"><h2>{ABOUT[shown][0]}, as the model chose it <AboutModel /></h2><span className="tag">Training {m.set!.version}</span></div>
        {m.set!.outdated && <Notice kind="warn">This training is out of date: the way it learns and trades was improved after it. A new one runs by itself. Wait for it before you judge this mode.</Notice>}
        {m.set!.source === "synthetic" && <Notice kind="warn">This was trained on made-up prices. It says nothing about real trading.</Notice>}
        <Facts found={found} />
        <h3 className="rule">What it did on past days, after costs, with $10,000</h3>
        <div className="scroll"><table className="fold"><thead><tr><th>Days</th><th className="n">Result</th><th className="n">Trades a day</th><th className="n">Worst day</th><th className="n">Days with a profit</th></tr></thead><tbody>
          <Row label={`${count(m.set!.learn.days, "day")} it was tuned on`} s={m.set!.learn} r={found.learned} /><Row label={<b>{count(m.set!.check.days, "newer day")} it had not seen</b>} s={m.set!.check} r={found.checked} /></tbody></table></div>
        {found.checked.net <= 0 && <Notice kind="warn">It lost money on the days it had not seen. Use it in Mock to learn more, not as a reason to expect a profit.</Notice>}
        {found.checked.per_day < (found.goal ?? m.set!.goal) && <p className="small muted">The goal is at least {found.goal ?? m.set!.goal} trades a day. On the newest days the model found {num(found.checked.per_day, 1)} a day, even though its settings were picked for that goal.</p>}
        <p className="tiny">Trained on {num(m.set!.examples, 0)} examples. {m.set!.learn.days < 30 && "That is only a few days, so treat this as a first draft. "}{!!m.set!.versions && `It is the best of ${m.set!.versions} versions of the model, compared on days that each had not learned from. `}It is trained again as more days come in, and you decide when to use the newer version. It never borrows money, sells short, trades outside regular hours or turns off the stop loss.</p>
        {live && !inUse && <Notice kind="warn">Switch to mock first. New settings are tried with pretend money before real money.</Notice>}
      </section> : waits ? <Notice>{ABOUT[shown][0]} is saved as your choice. It starts by itself in Mock when the training is done. Until then the settings under Custom are in use. <button type="button" className="link" disabled={act.busy} onClick={() => void forget()}>Stay on custom</button></Notice>
        : <Notice>The model chooses these values, and it has not finished its first training yet. You can already choose this mode. Until the training is done, the settings under Custom are in use.</Notice>)}
      {shown === "custom" && m.current !== "custom" && <Notice>These are the {ABOUT[m.current][0].toLowerCase()} values. Change any of them and save, and you are on Custom. Until then nothing changes.</Notice>}
      {(canChoose || act.error) && <div className="savebar">
        <div className="stack tight" style={{ flex: 1 }}><b>{newer && shown === m.current ? "A newer training is ready" : `${ABOUT[shown][0]} is not ${m.set ? "in use" : "saved"} yet`}</b>
          {act.error ? <Failed text={act.error} /> : <span className="small muted">{unsaved ? "Your unsaved custom changes will be dropped." : m.set ? "It starts at once, with its trained model." : "It starts when the training is done."}</span>}</div>
        <div className="row"><button className="btn" onClick={() => show(m.next ?? m.current)}>Cancel</button>
          <button className="btn primary" disabled={act.busy || locked || live || !canChoose} onClick={() => void use()}>{newer && shown === m.current ? "Use the newer training" : `Use ${name}`}</button></div>
      </div>}
    </>
  );
}

export const Facts = ({ found }: { found: Found }) => <dl className="facts">{found.facts.map((f) => <div key={f.label}><dt>{f.label}</dt><dd>{f.value}</dd></div>)}</dl>;

const Row = ({ label, s, r }: { label: ReactNode; s: Span; r: Result }) => (
  <tr><td className="wide">{label}<br /><span className="tiny">{day(s.from, false)} to {day(s.to)}</span></td><td className="n" data-k="Result"><b>{signed(r.net)}</b></td><td className="n" data-k="Trades a day">{num(r.per_day, 1)}</td>
    <td className="n" data-k="Worst day">{signed(r.worst_day)}</td><td className="n" data-k="Days with a profit">{r.winning_days} of {r.days}</td></tr>
);

const AboutModel = () => (
  <Info label="What is this model?">
    <b>What is this model?</b>
    <p>It studies past prices of your stocks and learns to guess one thing: when a trade looks possible, how far is the price likely to move in the next minutes, up to half an hour?</p>
    <ul>
      <li><b>How it thinks.</b> It asks many small yes-or-no questions, such as “is there more buying than usual?”, and adds up the answers. This method is called XGBoost.</li>
      <li><b>What it looks at.</b> Recent price moves, buying and selling pressure, trading volume, the orders that are waiting, and what similar stocks and the whole market are doing.</li>
      <li><b>How it learns.</b> It looks at every stock once a minute on past days and at what the price did next. Several versions compete, and the best one on days it had not learned from is used.</li>
      <li><b>What it decides.</b> Whether a trade is worth its cost. It also tries many settings on past days and picks the ones for Low risk and High risk.</li>
      <li><b>How it is checked.</b> The newest days are kept aside. It is tested on them only at the end, and you see that result.</li>
      <li><b>What it can’t do.</b> It doesn’t read the news or know the future. Good results in the past don’t promise a profit.</li>
    </ul>
  </Info>
);

function Training({ m }: { m: RiskModes }) {
  if (m.running) return (
    <section className="panel" role="status"><div className="panel-head"><h2>Training the model <AboutModel /></h2>{!!m.total && <span className="tag">{Math.floor((m.done! / m.total) * 100)}%</span>}</div>
      {!!m.total && <Progress label="Training" done={m.done! / m.total} />}
      <p className="muted">{m.step ?? "Getting ready"}.{m.minutes_left ? ` About ${m.minutes_left < 90 ? count(m.minutes_left, "minute") : `${num(m.minutes_left / 60, 1)} hours`} to go.` : ""} You can close this page. It pauses while a test runs or Mock or Live is trading, and goes on where it stopped.</p></section>
  );
  if (m.error) return <Notice kind="warn">{m.error}</Notice>;
  if (m.waits_for?.joining) return <Notice>New stocks were added, and their past prices are loading: {count(m.waits_for.joining, "day")} to go. After that the model learns them by itself. {m.set ? "Until you choose that training, Mock goes on with the stocks that the model already knows." : ""}</Notice>;
  if (m.set) return null;
  if (m.test_first && !m.waits_for) return <Notice>The training is paused while a test runs. It goes on by itself right after it, from where it stopped.</Notice>;
  return <Notice>{m.waits_for?.needs ? `The first training starts by itself when ${m.waits_for.needs} days of prices are stored. There are ${m.waits_for.stored} now.` : "The first training starts in a moment."}</Notice>;
}
