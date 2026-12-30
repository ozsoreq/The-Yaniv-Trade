"use client";

import { Notice, Progress } from "./ui";
import { count, day, num, signedPct } from "@/lib/format";
import { useData } from "@/lib/hooks";

type Way = { net_bps: number; right: number; trades: number; score: number; over_any: number; better: number; sure: { trades: number; net_bps: number | null }; verdict: "early" | "pays" | "better" | "no" };
type Hold = { ways: Record<"first" | "many" | "two", Way>; any_bps: number; moves_bps: number; size_match: number; way_match: number };
type Small = { trades: number; days: number; a_day?: number; minutes?: number; gross_bps?: number; net_bps?: number; right?: number; score?: number; verdict: "early" | "pays" | "maybe" | "costs" | "no" };
type Micro = { days: number; from: string | null; to: string | null; needs_score: number; needs_days: number; fund_cost_bps: number; ways: Record<string, Small> };
type Result = {
  micro?: Micro;
  stocks: number; traded: number; stored: number; from: string; to: string; days: number; needs_days: number; needs_score: number; picks: number; cost_bps: number;
  today: { net_bps: number; trades: number; hold_s: number } | null; holds: Record<"30" | "60" | "120" | "close", Hold>;
};
type Study = {
  running: boolean; step?: string; done?: number; total?: number; minutes_left?: number; error: string | null; why: string | null;
  waits_for: { keys?: boolean; off?: boolean; new_days?: number; needs_new?: number } | null; stocks: number; stored: number; wanted: number; result: Result | null;
};

const HOLDS = [["30", "30 minutes"], ["60", "1 hour"], ["120", "2 hours"], ["close", "Until the close"]] as const;
const WAYS = [["first", "Learns from our stocks"], ["many", "Learns from all stocks"], ["two", "Same, with two models"]] as const;
const VERDICT = { early: "Too early to say", pays: "Pays for itself", better: "Better, does not pay yet", no: "No clear gain" };
const SMALL: [string, string, string][] = [
  ["opening", "Busy openings", "Buys a stock that trades far more than usual at the open, once it passes its first high. Tight stop"],
  ["jump", "Big jumps on heavy trading", "Buys at 10:00 what opened much higher and held it, until the close"],
  ["weak_morning", "Strong stocks on a weak morning", "Buys at 10:30 what rose for weeks and falls today, until the close"],
  ["rebound", "Sharp drops", "Buys a stock that fell sharply within half an hour while the market did not, for an hour"],
  ["patient", "Sharp drops, with waiting orders", "The same, but it waits for its price, so it pays only the fees"],
  ["fund_break", "Index funds that break out", "Buys SPY or QQQ above their usual range for that time of the day"],
  ["fund_rebound", "Index funds after a sharp drop", "Buys SPY or QQQ after a fast fall, for an hour"],
  ["learned_60", "XGBoost picks from all stocks", "Every half hour the two it likes best, for an hour"],
  ["learned_close", "The same, until the close", "Every half hour the two it likes best"],
];
const SAYS = { early: "Too few trades to say", pays: "Pays for itself", maybe: "Made money, may be luck", costs: "Right, but costs eat it", no: "No gain" };
const pct = (bps: number) => signedPct(Math.round(bps) / 100 || 0, 2);

/** Whether holding longer, learning from many stocks and two models would choose better trades. It only measures. */
export function Wide() {
  const { data: s, error } = useData<Study>("/wide", 30_000);
  if (!s) return error === "Not Found" ? <Notice>The measurement of new ways to trade needs the newest engine. In Fly, open the app and choose “Deploy now”.</Notice> : null;
  const r = s.result, w = s.waits_for;
  return (
    <section className="panel">
      <div className="panel-head"><h2>Which small trades would pay for themselves?</h2><span className="tag">Only measures</span></div>
      <p>It tries small trades of minutes to hours on two years of past days in {num(s.stocks)} large stocks: some with fixed rules, some chosen by a model that learns longer holds, from more stocks, or with two models. It does not change any trade.</p>
      {s.running && <div role="status"><Progress label="Progress of the measurement of new ways" done={s.total ? s.done! / s.total : 0} />
        <p className="muted">{s.step ?? "Getting ready"}{s.total && s.step?.startsWith("Collecting") ? `, day ${num(s.done!)} of ${num(s.total)}` : ""}.{s.minutes_left ? ` About ${count(s.minutes_left, "minute")} to go.` : ""} It pauses while Mock or Live is trading, and goes on where it stopped.</p></div>}
      {s.error && !s.running && <Notice kind="warn">{s.error}</Notice>}
      {!s.running && w?.keys && <p className="muted">It needs real past prices from Alpaca, so it does not run with made-up prices.</p>}
      {!s.running && w?.off && <p className="muted">It is off, because “Automatic coach” is off under Capabilities.</p>}
      {!s.running && !s.error && !w && !r && <p className="muted">It starts by itself when nothing else is being learned or loaded.</p>}
      {r?.micro && <SmallTrades m={r.micro} stocks={r.stocks} />}
      {r && <>
        {r.micro && <h3>Trades that a model chooses in our stocks</h3>}
        <div className="scroll"><table className="fold"><thead><tr><th>Held for</th>{WAYS.map(([k, l]) => <th key={k}>{l}</th>)}<th className="n">Bought at any time</th></tr></thead>
          <tbody>{HOLDS.map(([h, label]) => <tr key={h}><td><b>{label}</b></td>{WAYS.map(([k, l]) => <td key={k} data-k={l}><Cell v={r.holds[h].ways[k]} /></td>)}
            <td className="n" data-k="Bought at any time">{pct(r.holds[h].any_bps)}</td></tr>)}</tbody></table></div>
        <p className="tiny">Average result of a trade in our {r.traded} stocks after a cost of about {num(r.cost_bps / 100, 2)}%, on {count(r.days, "day")}, {day(r.from, false)} to {day(r.to)}, that the models had not learned from. Every half hour, each way buys the {r.picks} stocks it likes best. The score says how sure the profit is: {num(r.needs_score, 0)} on at least {r.needs_days} days counts, and around 0 is luck. To pay for itself, a way must also clearly beat buying at any time.</p>
        <p className="tiny">{r.today ? `For comparison, the trades that the model in use now likes best made ${pct(r.today.net_bps)} each after costs on days it had not learned from, held for up to ${count(Math.round(r.today.hold_s / 60), "minute")}. ` : ""}The stocks were picked from those that are large today, which flatters every way of buying. Compare with “Bought at any time”.</p>
      </>}
    </section>
  );
}

function Cell({ v }: { v: Way }) {
  return <><b>{pct(v.net_bps)}</b> <span className={`tag ${v.verdict === "pays" ? "good" : ""}`}>{VERDICT[v.verdict]}</span><br />
    <span className="tiny">Score {num(v.score, 1)}. {num(v.right * 100, 0)}% of {num(v.trades)} trades made money. {v.sure.net_bps == null ? "It expected none to pay for itself." : `The ${num(v.sure.trades)} it expected to pay made ${pct(v.sure.net_bps)}.`}</span></>;
}

/** Small trades with fixed rules: what each earned before and after what it cost. */
function SmallTrades({ m, stocks }: { m: Micro; stocks: number }) {
  const paid = SMALL.filter(([k]) => m.ways[k]?.verdict === "pays");
  return <>
    <h3>Small trades in all {num(stocks)} stocks and two index funds</h3>
    <p>{paid.length ? <><b>{paid.map(([, l]) => l).join(", ")}</b> {paid.length === 1 ? "paid" : "each paid"} for {paid.length === 1 ? "itself" : "themselves"} on past days.</> : "None of them clearly paid for itself on past days."}</p>
    <div className="scroll"><table className="fold"><thead><tr><th>What it buys</th><th className="n">Trades a day</th><th className="n">Before costs</th><th className="n">After costs</th><th>Result</th></tr></thead>
      <tbody>{SMALL.filter(([k]) => m.ways[k]).map(([k, label, note]) => { const v = m.ways[k]; return (
        <tr key={k}><td className="wide"><b>{label}</b><br /><span className="tiny">{note}</span></td>
          <td className="n" data-k="Trades a day">{v.a_day == null ? "–" : num(v.a_day, 1)}</td><td className="n" data-k="Before costs">{v.gross_bps == null ? "–" : pct(v.gross_bps)}</td><td className="n" data-k="After costs"><b>{v.net_bps == null ? "–" : pct(v.net_bps)}</b></td>
          <td data-k="Result"><span className={`tag ${v.verdict === "pays" ? "good" : ""}`}>{SAYS[v.verdict]}</span>{v.score != null && <><br /><span className="tiny">Score {num(v.score, 1)}. {num(v.right! * 100, 0)}% of {num(v.trades)} trades made money.</span></>}</td></tr>); })}</tbody></table></div>
    <p className="tiny">Average result of one trade{m.from && m.to ? `, ${day(m.from, false)} to ${day(m.to)}` : ""}. The rules were fixed before they were tried. To pay for itself, a way must make money after costs in both halves of the time, with a score of {num(m.needs_score, 0)} on at least {m.needs_days} days; around 0 is luck. A trade in an index fund costs about {num(m.fund_cost_bps / 100, 3)}%, far less than one in a stock.</p>
  </>;
}
