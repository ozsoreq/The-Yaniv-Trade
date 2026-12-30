"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { DayNews } from "@/components/DayNews";
import { useStatus } from "@/components/Shell";
import { Failed, Head, Loading, Notice, Progress } from "@/components/ui";
import { HowItLearns, Learned, LearningNow } from "@/components/Learning";
import { Slow } from "@/components/Slow";
import { Wide } from "@/components/Wide";
import { api } from "@/lib/api";
import { count, day, num, signed } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import type { Plays } from "@/lib/plays";
import type { Change } from "@/lib/types";

type Tally = { trades: number; net: number; gross: number; cost: number; win_rate: number | null };
type Pair = { current: Tally; new: Tally };
type Span = { from: string; to: string; days: number };
type Model = "ridge" | "trees";
type Contest = { used: Model; chosen: Model; score: number; needed: number; results: Record<Model, Tally & { samples: number; correlation: number }> };
type Report = {
  version: number; status: "proposed" | "approved" | "rejected" | "replaced" | "nothing"; created_at: string; learn: Span; check: Span; tried: number; source: string;
  own: Record<string, string[]>; new_weights: boolean; models?: Contest; changes: Change[]; learned: Pair; checked: Pair | null; score: number | null; better: boolean; why: string | null;
  stocks: Record<string, { learned: Pair; checked: Pair }>;
};
type Waits = { off?: boolean; stored?: number; needs?: number; new_days?: number; needs_new?: number };
type Coach = { running: boolean; error: string | null; waits_for: Waits | null; step?: string; done?: number; total?: number; minutes_left?: number; reports: Report[] };

const STATUS = { proposed: "Waits for you", approved: "Approved", rejected: "Rejected", replaced: "Replaced by a newer run", nothing: "No change" };
const MODEL: Record<Model, string> = { ridge: "Weighted sum (ridge)", trees: "Decision trees (XGBoost)" };
const time = (m: number) => (m < 90 ? count(m, "minute") : `${num(m / 60, 1)} hours`);

export default function CoachPage() {
  const { status } = useStatus();
  const { data: p, error } = useData<Plays>("/plays", 15_000);
  if (!status || (!p && !error)) return <Loading />;
  if (!p || (!p.on && !p.report)) return <OldCoach />; // an engine without both strategies, or without real prices
  const old = status.five_minutes === true;
  return (
    <>
      <Head title="Coach">Both strategies learn from every new day, and try to improve themselves each night.</Head>
      <LearningNow v={p.learning} first={!p.ready} />
      {p.report && <Learned r={p.report} />}
      <HowItLearns />
      {old ? <OldCoach part /> : <p className="muted">The coach of the five-minute trades rests while those are off. You can turn them on at the bottom of the <Link href="/mock">Mock screen</Link>.</p>}
    </>
  );
}

/** The coach of the five-minute trades. */
function OldCoach({ part = false }: { part?: boolean }) {
  const { data, error, reload } = useData<Coach>("/coach", 10_000);
  const { reload: status } = useStatus();
  if (!data && error === "Not Found") return <><Head title="Coach">It tests other settings on past days by itself.</Head><Notice kind="warn">The engine still runs an older version without the coach. In Fly, open the app and choose “Deploy now”.</Notice></>;
  if (!data) return <Loading error={error} />;
  const [last, ...older] = data.reports;
  return (
    <>
      {part ? <div className="head"><div><h2>Coach of the five-minute trades</h2><p className="muted">It suggests a change only when that clearly worked better on past days. Nothing changes until you approve it.</p></div></div>
        : <Head title="Coach">It tests other settings on past days by itself, and suggests a change only when that clearly worked better. Nothing changes until you approve it.</Head>}
      <Now c={data} />
      {last && <Latest key={last.version} r={last} done={async () => { await Promise.all([reload(), status()]); }} />}
      {older.length > 0 && <section className="panel"><h2>Earlier runs</h2><div className="scroll"><table className="fold">
        <thead><tr><th>Run</th><th>Result</th><th>Tested on</th><th className="n">Your settings</th><th className="n">Coach’s settings</th></tr></thead>
        <tbody>{older.map((r) => <tr key={r.version}><td className="nowrap">{r.version}</td><td data-k="Result">{STATUS[r.status]}</td>
          <td className="nowrap" data-k="Tested on">{day(r.check.from, false)} to {day(r.check.to)}</td>
          <td className="n" data-k="Your settings">{r.checked ? signed(r.checked.current.net) : "–"}</td><td className="n" data-k="Coach’s settings">{r.checked ? signed(r.checked.new.net) : "–"}</td></tr>)}</tbody></table></div></section>}
      <Wide />
      <Slow />
      <DayNews />
      <section className="panel"><h2>What the coach may change</h2>
        <p>The stop loss, the profit target, the time limit, how strict it is about entering, and the model that predicts each move: how strongly each signal counts for each stock, or decision trees if they clearly do better.</p>
        <p className="muted">It never touches how much money goes into a trade, the daily loss limit, the kill switch or the checks before real money.</p></section>
    </>
  );
}

function Now({ c }: { c: Coach }) {
  if (c.running) {
    const known = !!c.total;
    return (
      <section className="panel" role="status"><div className="panel-head"><h2>Working on it</h2>{known && <span className="tag">{Math.floor((c.done! / c.total!) * 100)}%</span>}</div>
        {known && <Progress label="Coach progress" done={c.done! / c.total!} />}
        <p className="muted">{c.step ?? "Getting ready"}.{c.minutes_left ? ` About ${time(c.minutes_left)} to go.` : ""} You can close this page. It pauses while Mock or Live is trading, and goes on where it stopped.</p>
      </section>
    );
  }
  if (c.error) return <Notice kind="warn">{c.error}</Notice>;
  const w = c.waits_for;
  if (w?.off) return <Notice>The coach is off. Turn on “Automatic coach” under <Link href="/capabilities">Capabilities</Link>.</Notice>;
  if (w?.needs) return (
    <section className="panel"><div className="panel-head"><h2>Waiting for past prices</h2><span className="tag">{w.stored} of {w.needs} days</span></div>
      <Progress label="Days the coach needs" done={Math.min(1, w.stored! / w.needs)} />
      <p className="muted">The coach starts by itself when {w.needs} days are in: 5 to learn what is normal, 40 or more to try settings on, and the newest 20 to check the result.</p></section>
  );
  if (w?.needs_new) return <Notice>The next run starts when {w.needs_new} newer trading days are in. There {w.new_days === 1 ? "is" : "are"} {w.new_days} now. Testing the same days again would only find luck.</Notice>;
  return <Notice>The next run starts in a moment, when nothing else is busy.</Notice>;
}

function Latest({ r, done }: { r: Report; done: () => Promise<void> }) {
  const { status } = useStatus();
  const act = useAction();
  const decide = (d: "approve" | "reject") => act.run(async () => { await api.post(`/coach/${r.version}/${d}`); await done(); });
  const live = status?.mode === "live";
  return (
    <>
      <section className="panel"><div className="panel-head"><h2>{r.better ? "The coach found something better" : "No change"}</h2><span className={`tag ${r.status === "proposed" || r.status === "approved" ? "good" : ""}`}>{STATUS[r.status]}</span></div>
        {r.source === "synthetic" && <Notice kind="warn">This run used made-up prices. It says nothing about real trading.</Notice>}
        <p>{r.better ? `It tried ${count(r.tried, "setup")}. The best one also made more on ${r.check.days} newer days it had not seen, by more than luck usually explains. Past days are still no promise.`
          : `It tried ${count(r.tried, "setup")}. ${r.why}`}</p>
        <div className="scroll"><table className="fold"><thead><tr><th>Result after costs, with $10,000</th><th className="n">Your settings</th><th className="n">Coach’s settings</th></tr></thead><tbody>
          <Row label={`The ${r.learn.days} days it learned from`} note={`${day(r.learn.from, false)} to ${day(r.learn.to)}`} p={r.learned} />
          {r.checked && <Row label={<b>The {r.check.days} days it had not seen</b>} note={`${day(r.check.from, false)} to ${day(r.check.to)}`} p={r.checked} />}
        </tbody></table></div>
        <Failed text={act.error} />
        {r.status === "proposed" && <>{live && <Notice kind="warn">Switch to mock on the <Link href="/control">Control screen</Link> to approve this. New settings are tried with pretend money first.</Notice>}
          <div className="row end"><button className="btn" disabled={act.busy} onClick={() => void decide("reject")}>Reject</button>
            <button className="btn primary" disabled={act.busy || live} onClick={() => void decide("approve")}>Approve and use in Mock</button></div></>}
      </section>
      {(r.changes.length > 0 || r.new_weights) && <section className="panel"><h2>{r.better ? "What would change" : "What it tried last"}</h2>
        {r.new_weights && <p>{r.models?.chosen === "trees" ? "A new model of decision trees (XGBoost)" : "New signal weights for each stock"}, learned from the price moves on those days.</p>}
        {r.changes.length > 0 && <div className="scroll"><table className="fold"><thead><tr><th>Setting</th><th>Stock</th><th className="n">Now</th><th className="n">Coach</th></tr></thead>
          <tbody>{r.changes.map((c) => <tr key={`${c.capability}${c.setting}${c.stock}`}><td className="wide">{c.capability}: {c.setting.toLowerCase()}</td><td data-k="Stock">{c.stock ?? (r.changes.some((x) => x.stock && x.capability === c.capability && x.setting === c.setting) ? "All the others" : "All stocks")}</td><td className="n" data-k="Now">{c.from}</td><td className="n" data-k="Coach"><b>{c.to}</b></td></tr>)}</tbody></table></div>}
      </section>}
      {r.models && <Models m={r.models} days={r.learn.days} learned={r.new_weights} />}
      {r.checked && <section className="panel"><h2>Stock by stock, on the days it had not seen</h2>
        <div className="scroll"><table className="fold"><thead><tr><th>Stock</th><th className="n">Trades, yours</th><th className="n">Result, yours</th><th className="n">Trades, coach</th><th className="n">Result, coach</th><th>Settings of its own</th></tr></thead>
          <tbody>{Object.entries(r.stocks).map(([s, x]) => <tr key={s}><td><b>{s}</b></td><td className="n" data-k="Trades, yours">{x.checked.current.trades}</td><td className="n" data-k="Result, yours">{signed(x.checked.current.net)}</td>
            <td className="n" data-k="Trades, coach">{x.checked.new.trades}</td><td className="n" data-k="Result, coach">{signed(x.checked.new.net)}</td><td className="muted" data-k="Settings of its own">{r.own[s]?.join(", ") ?? "Moves with the others"}</td></tr>)}</tbody></table></div>
        <p className="tiny">A stock gets settings of its own only when its own trades clearly support it. With few trades, one stock’s result is mostly luck.</p></section>}
    </>
  );
}

const Row = ({ label, note, p }: { label: ReactNode; note: string; p: Pair }) => (
  <tr><td className="wide">{label}<br /><span className="tiny">{note}</span></td>{(["current", "new"] as const).map((k) => <td key={k} className="n" data-k={k === "new" ? "Coach’s settings" : "Your settings"}><b>{signed(p[k].net)}</b><br /><span className="tiny">{count(p[k].trades, "trade")}</span></td>)}</tr>
);

function Models({ m, days, learned }: { m: Contest; days: number; learned: boolean }) {
  const silent = m.results.ridge.trades + m.results.trees.trades === 0;
  const other = m.used === "ridge" ? "trees" : "ridge";
  return (
    <section className="panel"><h2>Two models compared</h2>
      <p>{silent ? `Neither learned model found a trade worth its cost on these days.${learned ? "" : " The model you use now stays."}`
        : !learned ? "Neither learned model earned more than the starting weights that were set by hand, so those stay."
        : m.chosen === m.used ? `The coach kept the ${MODEL[m.used].toLowerCase().replace("xgboost", "XGBoost")}. The other model scored ${num(m.score, 1)} against it, and needs ${num(m.needed, 1)} to take over.`
        : `The coach picked the ${MODEL[other].toLowerCase().replace("xgboost", "XGBoost")}. It beat the other model with a score of ${num(m.score, 1)}, and needed ${num(m.needed, 1)}.`}</p>
      <div className="scroll"><table className="fold"><thead><tr><th>Model</th><th className="n">Result after costs</th><th className="n">Trades</th><th className="n">Match with real moves</th></tr></thead>
        <tbody>{(["ridge", "trees"] as const).map((k) => <tr key={k}><td>{learned && !silent && k === m.chosen ? <b>{MODEL[k]}</b> : MODEL[k]}</td><td className="n" data-k="Result after costs">{signed(m.results[k].net)}</td>
          <td className="n" data-k="Trades">{m.results[k].trades}</td><td className="n" data-k="Match with real moves">{num(m.results[k].correlation * 100, 1)}%</td></tr>)}</tbody></table></div>
      <p className="tiny">Both used your current settings on the {days} days the coach learned from. Neither was judged on a day it had learned from. 100% would mean it predicted every move perfectly. In trading, a few percent is already a lot.</p></section>
  );
}
