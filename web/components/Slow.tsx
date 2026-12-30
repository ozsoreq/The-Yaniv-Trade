"use client";

import { Notice, Progress } from "./ui";
import { count, day, monthYear, num, pct, signedPct } from "@/lib/format";
import { useData } from "@/lib/hooks";

type Side = {
  year_pct: number; worst_fall_pct: number; halves: [number, number]; range: [number, number]; by_year: Record<string, number>; traded_pct: number;
  ahead_of_fund?: number; ahead_of_all?: number; worst_half?: number; score?: number; verdict?: "pays" | "maybe" | "no";
};
type Rule = "fund" | "all" | "best10" | "best20" | "learned";
type Result = {
  from: string; to: string; learned_from: string; halves_at: string; stocks: number; most_traded: number; gone: number; gone_found: number; clear: number; cost_bps: number; needs_score: number;
  flattered_pct: number; rules: Record<Rule, { plain: Side; brake: Side }>; now: { picks: { symbol: string; rise_pct: number }[]; calm: boolean };
};
type Study = {
  running: boolean; step?: string; done?: number; total?: number; error: string | null; waits_for: { keys?: boolean; off?: boolean; new_days?: number; needs_new?: number } | null; stocks: number; result: Result | null;
};

const VERDICT = { pays: "Passed", maybe: "Ahead, may be luck", no: "Did not pass" };

/** Whether holding strong stocks for weeks would have beaten an index fund over ten years. It only measures. */
export function Slow() {
  const { data: s, error } = useData<Study>("/slow", 30_000);
  if (!s) return error === "Not Found" ? <Notice>The ten-year check needs the newest engine. In Fly, open the app and choose “Deploy now”.</Notice> : null;
  const r = s.result, w = s.waits_for;
  const rules: [Rule, string, string][] = r ? [
    ["fund", "An S&P 500 fund", "Bought once and kept. This is what the others have to beat"], ["all", `The ${r.most_traded} most traded stocks`, "The same money in each"],
    ["best10", "The 10 strongest of them", "Those that rose most over the past year"], ["best20", "The 20 strongest of them", "Calmer, for Low risk"],
    ["learned", "The 10 that XGBoost likes best", `Only from ${monthYear(r.learned_from)} on, after it had learned`],
  ] : [];
  return (
    <section className="panel">
      <div className="panel-head"><h2>Would holding strong stocks for weeks pay?</h2><span className="tag">Only measures</span></div>
      <p>It replays about ten years of daily prices, with the falls of 2018, 2020 and 2022. Stocks are picked again once a month and held overnight. The brake sells half while the market is clearly falling. It does not change any trade.</p>
      {s.running && <div role="status"><Progress label="Progress of the ten-year check" done={s.total ? s.done! / s.total : 0} /><p className="muted">{s.step ?? "Getting ready"}…</p></div>}
      {s.error && !s.running && <Notice kind="warn">{s.error}</Notice>}
      {!s.running && w?.keys && <p className="muted">It needs real past prices from Alpaca, so it does not run with made-up prices.</p>}
      {!s.running && w?.off && <p className="muted">It is off, because “Automatic coach” is off under Capabilities.</p>}
      {!s.running && !s.error && !w && !r && <p className="muted">It starts by itself when nothing else is being learned or loaded.</p>}
      {r && <>
        <div className="scroll"><table className="fold"><thead><tr><th>What it holds</th><th className="n">A year</th><th className="n">Worst fall</th><th className="n">A year, with the brake</th><th className="n">Worst fall, with the brake</th><th>Against the fund</th></tr></thead>
          <tbody>{rules.map(([k, label, note]) => { const { plain: p, brake: b } = r.rules[k]; return (
            <tr key={k}><td className="wide"><b>{label}</b><br /><span className="tiny">{note}</span></td>
              <td className="n" data-k="A year"><b>{signedPct(p.year_pct, 1)}</b></td><td className="n" data-k="Worst fall">{pct(p.worst_fall_pct, 0)}</td>
              <td className="n" data-k="A year, with the brake"><b>{signedPct(b.year_pct, 1)}</b></td><td className="n" data-k="Worst fall, with the brake">{pct(b.worst_fall_pct, 0)}</td>
              <td className="full" data-k={p.verdict ? "Against the fund" : undefined}>{p.verdict && <><span className={`tag ${p.verdict === "pays" ? "good" : ""}`}>{VERDICT[p.verdict]}</span><br />
                <span className="tiny">{num(Math.abs(p.ahead_of_fund!), 1)} points a year {p.ahead_of_fund! < 0 ? "behind" : "ahead"}. Score {num(p.score!, 1)}.</span></>}</td></tr>); })}</tbody></table></div>
        <p className="tiny">{day(r.from)} to {day(r.to)}, after a cost of {num(r.cost_bps / 100, 2)}% for each purchase and sale. To pass, a rule must beat both the fund and all {r.most_traded} stocks by {num(r.clear, 0)} points a year, be ahead in both halves of the time, and reach a score of {num(r.needs_score, 0)}. Around 0 is luck.</p>
        <p className="tiny">{num(r.gone_found)} of {num(r.gone)} companies that have disappeared since are included{r.gone_found < r.gone * 0.75 ? ", which is too few, so the bar is higher" : ""}. With only the stocks that are large today, the 10 strongest would have shown {signedPct(r.flattered_pct, 1)} a year instead of {signedPct(r.rules.best10.plain.year_pct, 1)}. Depending on the day it starts, that rule made between {signedPct(r.rules.best10.plain.range[0], 1)} and {signedPct(r.rules.best10.plain.range[1], 1)}.</p>
        <p>On {day(r.to)}, the rule would hold {r.now.picks.map((p) => p.symbol).join(", ")}. {r.now.calm ? "The brake is off." : "The brake is on, so only with half the money."}</p>
        <details><summary>Year by year</summary><div className="scroll"><table className="fold three"><thead><tr><th>Year</th><th className="n">Fund</th><th className="n">10 strongest</th><th className="n">With the brake</th></tr></thead>
          <tbody>{Object.keys(r.rules.fund.plain.by_year).sort().map((y) => <tr key={y}><td><b>{y}</b></td>{([["Fund", "fund", "plain"], ["10 strongest", "best10", "plain"], ["With the brake", "best10", "brake"]] as const).map(([l, k, b]) =>
            <td key={l} className="n" data-k={l}>{signedPct(r.rules[k][b].by_year[y], 1)}</td>)}</tr>)}</tbody></table></div></details>
      </>}
      {!s.running && r && w?.needs_new != null && <p className="tiny">It runs again after {count(w.needs_new - (w.new_days ?? 0), "more trading day")}.</p>}
    </section>
  );
}
