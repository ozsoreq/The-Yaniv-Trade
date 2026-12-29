"use client";

import { Notice, Progress } from "./ui";
import { count, day, num } from "@/lib/format";
import { useData } from "@/lib/hooks";

type Source = { on: boolean; count: number; why: string | null; from: number | null; to: number | null };
type Version = { match: number; picked_bps: number; score?: number; days?: number; verdict?: "early" | "helps" | "no"; without?: { match: number; picked_bps: number } };
type Group = { kind: string; days: number; range: number };
type Result = {
  source: string; days: number; from: string; to: string; news_days: number; needs_days: number; needs_score: number; stored: number;
  targets: Record<"size" | "direction", { versions: Partial<Record<"now" | "day" | "news", Version>>; all_bps: number }>; groups: Group[];
};
type Study = { running: boolean; step?: string; done?: number; total?: number; error: string | null; waits_for: { off?: boolean; stored?: number; needs?: number } | null; sources: { article: Source; filing: Source }; result: Result | null };

const VERDICT = { early: "Too early to say", helps: "Helps", no: "No clear help" };
const ADDED = [["day", "The kind of day"], ["news", "Counting news"]] as const;
const TARGET = [["size", "How far it moves"], ["direction", "Which way it moves"]] as const;
const GROUPS: Record<string, string> = {
  much_news: "Much more news overnight than usual", usual_news: "About the usual news", results: "Reported results", deal: "Filed a major deal", other_filing: "Filed other company news",
  jumped: "Opened far from yesterday’s price", no_jump: "Opened near yesterday’s price",
};

/** Whether news and the kind of day would help the model. It only measures. */
export function DayNews() {
  const { data: s, error } = useData<Study>("/day-news", 30_000);
  if (!s) return error === "Not Found" ? <Notice>Counting news needs the newest engine. In Fly, open the app and choose “Deploy now”.</Notice> : null;
  const r = s.result, w = s.waits_for;
  return (
    <section className="panel">
      <div className="panel-head"><h2>Would news help?</h2><span className="tag">Only measures</span></div>
      <p>It counts the news about each stock and looks at what kind of day it is, then checks on past days whether that would have improved the guesses. It does not change any trade.</p>
      {s.running && <div role="status"><Progress label="Progress of the measurement" done={s.total ? s.done! / s.total : 0} /><p className="muted">{s.step ?? "Getting ready"}…</p></div>}
      {s.error && !s.running && <Notice kind="warn">{s.error}</Notice>}
      {!s.running && w?.needs && <p className="muted">It starts by itself when {w.needs} days of prices are stored. There are {w.stored} now.</p>}
      {!s.running && w?.off && <p className="muted">It is off, because “Automatic coach” is off under Capabilities.</p>}
      {r?.source === "synthetic" && <Notice kind="warn">These prices are made up, so the result says nothing about real trading.</Notice>}
      {r && <>
        <div className="scroll"><table className="fold"><thead><tr><th>Added to the model</th>{TARGET.map(([k, l]) => <th key={k}>{l}</th>)}</tr></thead>
          <tbody>{ADDED.map(([v, label]) => <tr key={v}><td><b>{label}</b></td>{TARGET.map(([t, l]) => <td key={t} data-k={l}><Cell v={r.targets[t].versions[v]} needs={r.needs_days} score={r.needs_score} /></td>)}</tr>)}</tbody></table></div>
        <p className="tiny">Measured on {count(r.days, "day")}, {day(r.from, false)} to {day(r.to)}, always with guesses for days the model had not learned from. A score of {num(r.needs_score, 0)} on at least {r.needs_days} days counts as help; around 0 is luck. The picked moments are the tenth that the model liked best, over the next 30 minutes and before costs.</p>
        {r.groups.length > 0 && <div className="scroll"><table className="fold"><thead><tr><th>Days on which a stock…</th><th className="n">How far it moved</th><th className="n">Days</th></tr></thead>
          <tbody>{r.groups.map((g) => <tr key={g.kind}><td className="wide">{GROUPS[g.kind] ?? g.kind}</td><td className="n" data-k="How far it moved"><b>{num(g.range, 2)}×</b> its normal day</td><td className="n" data-k="Days">{num(g.days)}</td></tr>)}</tbody></table></div>}
        {r.groups.length > 0 && <p className="tiny">Each stock counts by itself, so one trading day can add up to ten. A few days in a row say little.</p>}
      </>}
      <h3>Where the news comes from</h3>
      <ul className="lines">
        <From name="News articles" from="Benzinga, through Alpaca" s={s.sources.article} off="Needs the Alpaca keys" />
        <From name="Company filings" from="the SEC: deals, results, new executives" s={s.sources.filing} off="Needs SEC_USER_AGENT in Fly" />
      </ul>
    </section>
  );
}

function Cell({ v, needs, score }: { v?: Version; needs: number; score: number }) {
  if (!v?.verdict || !v.without) return <span className="muted">No news collected yet</span>;
  return <><span className={`tag ${v.verdict === "helps" ? "good" : ""}`}>{VERDICT[v.verdict]}</span><br />
    <span className="tiny">{v.verdict === "early" ? `${v.days} of ${needs} days. ` : ""}Score {num(v.score!, 1)}{v.verdict === "early" ? "" : ` of ${num(score, 0)}`}. Picked moments moved {num(v.picked_bps / 100, 2)}%, and {num(v.without.picked_bps / 100, 2)}% without it.</span></>;
}

const date = (ts: number) => day(new Date(ts * 1000).toISOString().slice(0, 10));
const From = ({ name, from, s, off }: { name: string; from: string; s: Source; off: string }) => (
  <li><span><b>{name}</b><br /><span className="small muted">From {from}{s.on && s.why ? `. ${s.why}` : s.count && s.from ? `. Since ${date(s.from)}` : ""}</span></span>
    <span className={`tag ${s.on && s.count && !s.why ? "good" : ""}`}>{!s.on ? off : s.why && !s.count ? "Not available" : s.count ? num(s.count) : "Not collected yet"}</span></li>
);
