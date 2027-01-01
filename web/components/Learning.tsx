"use client";

import Link from "next/link";
import { count, day, num, pct, signedPct, tone } from "@/lib/format";
import type { Lab, LearningReport, LearningView, WatchReport } from "@/lib/plays";
import { Figures, Notice, Progress } from "./ui";

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const left = (m: number) => (m < 90 ? count(m, "minute") : `${num(m / 60, 1)} hours`);

/** What the nightly learning is doing. `first` while nothing was learned yet, so the strategies have to wait for it. */
export function LearningNow({ v, first }: { v: LearningView; first: boolean }) {
  if (v.running) {
    const share = v.total ? v.done! / v.total : 0;
    return (
      <section className="panel" role="status"><div className="panel-head"><h2>{first ? "Learning from ten years of prices" : "Learning from the newest prices"}</h2><span className="tag">{Math.floor(share * 100)}%</span></div>
        <Progress label="Progress of the learning" done={share} />
        <p className="muted">{v.step ?? "Getting ready"}.{v.minutes_left && v.minutes_left > 1 ? ` About ${left(v.minutes_left)} to go.` : ""} You can close this page; the engine carries on.
          {first && " The first time has several steps: load the prices, learn year after year, and then make the model. That takes an hour or two, and it only happens once. Both strategies start by themselves when it is done."}</p></section>
    );
  }
  if (v.error) return <Notice kind="warn">{v.error}</Notice>;
  if (v.waits_for?.keys) return <Notice>Both strategies need real prices from Alpaca. Add your Alpaca keys to the engine’s secrets, and they start by themselves.</Notice>;
  if (v.waits_for?.off) return <Notice kind={first ? "warn" : ""}>The nightly learning is off. Turn on “Automatic coach” under <Link href="/capabilities">Capabilities</Link>.</Notice>;
  if (v.waits_for?.test) return <Notice>The learning waits until the test of the five-minute trades is over. You can stop that test on the <Link href="/test">Test</Link> screen.</Notice>;
  if (!first) return null;
  return <Notice>{v.waits_for?.close ? "The learning goes on five minutes after the market closes." : "The first learning starts in a moment, when nothing else is busy."}</Notice>;
}

/** What both strategies learned, tried and changed. */
export function Learned({ r }: { r: LearningReport }) {
  const years = Object.keys(r.night.by_year).sort();
  return (
    <>
      <section className="panel"><div className="panel-head"><h2>What it learned from the past</h2><span className="tag">Up to {day(r.newest)}</span></div>
        <p>Every year was decided by a model that knew only the years before it, so none of these results were known when it learned. They are after costs. The recipe itself was chosen after seeing these years, so expect clearly less from now on. The Test screen buys whole shares and pays exact fees, so its numbers are a little lower.</p>
        <Figures main={{ label: "Night strategy, a year", value: signedPct(r.night.year_pct, 1), tone: tone(r.night.year_pct), note: `Worst fall ${pct(Math.abs(r.night.worst_fall_pct))}. ${pct(r.night.won_pct, 0)} of nights won` }}
          rest={[{ label: "Day strategy, a year", value: signedPct(r.day.year_pct, 1), tone: tone(r.day.year_pct), note: `Worst fall ${pct(Math.abs(r.day.worst_fall_pct))}. ${pct(r.day.won_pct, 0)} of days won` },
            { label: "S&P 500 index fund, a year", value: signedPct(r.fund.year_pct, 1), note: `Worst fall ${pct(Math.abs(r.fund.worst_fall_pct))}` },
            { label: "Stocks it learned from", value: num(r.stocks_seen), note: "Companies that are gone are included" }]} />
        <details><summary>Year by year</summary><div className="scroll"><table className="fold three"><thead><tr><th>Year</th><th className="n">Night</th><th className="n">Day</th><th className="n">Index fund</th></tr></thead>
          <tbody>{years.map((y) => <tr key={y}><td><b>{y}</b></td>{([["Night", r.night], ["Day", r.day], ["Index fund", r.fund]] as const).map(([k, x]) => { const v = x.by_year[y]; return <td key={k} className={`n ${v === undefined ? "" : tone(v)}`} data-k={k}>{v === undefined ? "–" : signedPct(v, 1)}</td>; })}</tr>)}</tbody></table></div></details>
      </section>
      <LabPanel title="Night strategy: what it tries" lab={r.night.lab} more={`It uses a model of decision trees (XGBoost), learned up to ${day(r.model.learned_to)}, and holds the ${r.model.stocks} best stocks.`} />
      <LabPanel title="Day strategy: what it tries" lab={r.day.lab} more={r.day.chosen?.length ? `This year it trades ${r.day.chosen.join(", ")}. They were chosen from the years before.` : ""} />
      {r.watch && <Watched w={r.watch} />}
    </>
  );
}

/** Ideas that looked good on past years, but not clearly enough for money. */
function Watched({ w }: { w: WatchReport }) {
  const nights = w.nights > 0, v = (x: number) => <td className={`n ${nights ? tone(x) : ""}`} data-k="Made">{nights ? signedPct(x, 2) : "–"}</td>;
  return (
    <section className="panel" aria-label="Only watched, without money"><div className="panel-head"><h2>Only watched, without money</h2><span className="tag">After {day(w.began, false)}</span></div>
      <p>Three ideas that looked good on past years, but not clearly enough. The engine writes down every day what they would have made. Only new days count, and it takes some months to tell skill from luck.</p>
      <div className="scroll"><table className="fold"><thead><tr><th>Nights</th><th className="n">New nights</th><th className="n">Made</th></tr></thead><tbody>
        <tr><td className="wide">The night strategy as it is, with all of the money every night</td><td className="n" data-k="New nights">{w.nights}</td>{v(w.made)}</tr>
        <tr><td className="wide">The same, but out of the market on weak evenings{w.weak > 0 && ` (${w.weak} so far)`}</td><td className="n" data-k="New nights">{w.nights}</td>{v(w.cash)}</tr>
        <tr><td className="wide">Stocks that three versions of the model choose together</td><td className="n" data-k="New nights">{w.nights}</td>{v(w.vote)}</tr>
      </tbody></table></div>
      <p>Betting against stocks that rose strongly the day before: {w.fade_each === null ? "none so far." : `${count(w.fades, "bet")} on ${count(w.days, "day")}, ${signedPct(w.fade_each, 2)} each on average.`} <span className="muted">That would need borrowed shares, which are often not to be had, so this number is better than reality. It breaks your rule to only buy, so it stays on paper.</span></p>
    </section>
  );
}

const RESULT = (n: Lab["notes"][number]) => (n.good ? "Watched on new days" : n.whole ? "Not clearly better" : "Worse, stopped early");

function LabPanel({ title, lab, more }: { title: string; lab: Lab; more: string }) {
  const notes = lab.notes; // the newest first
  return (
    <section className="panel"><div className="panel-head"><h2>{title}</h2><span className="tag">{count(lab.tried, "change")} tried</span></div>
      <p>{more} {lab.since ? `Since ${day(lab.since)} it uses a change of its own: it ${lab.changed}.` : "It still uses the recipe it started with."}</p>
      {lab.watched.length > 0 && <div className="scroll"><table className="fold"><thead><tr><th>Watched on new days</th><th>Since</th><th className="n">New days</th><th className="n">Ahead by</th></tr></thead>
        <tbody>{lab.watched.map((w) => <tr key={w.words + w.since}><td className="wide">{w.role === "before" ? `The recipe before: ${w.words}` : cap(w.words)}</td><td data-k="Since">{day(w.since, false)}</td><td className="n" data-k="New days">{w.days}</td><td className="n" data-k="Ahead by">{w.gain_bps === null ? "–" : `${signedPct(w.gain_bps / 100, 3)} a day`}</td></tr>)}</tbody></table></div>}
      {lab.changes.length > 0 && <div><h3>What it changed by itself</h3><ul className="lines">{lab.changes.slice(0, 8).map((c) => <li key={c.day + c.words}><span>{c.what === "new" ? `Took over: ${c.words}` : c.what === "back" ? `Went back to: ${c.words}` : `Dropped after watching: ${c.words}`}<br /><span className="tiny">{day(c.day)}, after {count(c.days, "new day")}</span></span></li>)}</ul></div>}
      {notes.length > 0 && <details><summary>{notes.length === 1 ? "The change" : `The last ${Math.min(notes.length, 40)} changes`} it tried</summary><div className="scroll"><table className="fold"><thead><tr><th>What was changed</th><th className="n">Ahead by</th><th className="n">Score</th><th className="n">Needed</th><th>Result</th></tr></thead>
        <tbody>{notes.slice(0, 40).map((n, i) => <tr key={i}><td className="wide">{cap(n.words)}</td><td className="n" data-k="Ahead by">{signedPct(n.gain_bps / 100, 3)} a day</td><td className="n" data-k="Score">{num(n.t, 1)}</td><td className="n" data-k="Needed">{num(n.needed, 1)}</td><td data-k="Result">{RESULT(n)}</td></tr>)}</tbody></table></div></details>}
    </section>
  );
}

/** How a change gets in. */
export const HowItLearns = () => (
  <section className="panel"><h2>How it improves itself</h2>
    <ul className="check-list">
      {["Every evening after the close it adds the newest prices, and measures how both strategies did that day.",
        "Then it makes up changes to its own recipes and replays each one on all years since 2019. The more it has tried, the higher the score that a change needs, because with many tries something always looks good by luck.",
        "A change that passes is not used yet. It is watched on at least 21 new trading days that nobody has seen, and takes over only if it stays ahead there.",
        "The recipe before is watched as well. If it does clearly better from then on, the strategy goes back to it."].map((x, i) => <li key={x}><b>{i + 1}</b><span>{x}</span></li>)}
    </ul>
    <p className="muted">Most changes fail, and that is how it should be. It never changes how much money is used, and it only works with pretend money.</p></section>
);
