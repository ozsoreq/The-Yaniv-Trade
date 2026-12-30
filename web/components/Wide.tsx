"use client";

import { Notice, Progress } from "./ui";
import { count, day, num, signedPct } from "@/lib/format";
import { useData } from "@/lib/hooks";

type Way = { net_bps: number; right: number; trades: number; score: number; over_any: number; better: number; sure: { trades: number; net_bps: number | null }; verdict: "early" | "pays" | "better" | "no" };
type Hold = { ways: Record<"first" | "many" | "two", Way>; any_bps: number; moves_bps: number; size_match: number; way_match: number };
type Result = {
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
const pct = (bps: number) => signedPct(bps / 100, 2);

/** Whether holding longer, learning from many stocks and two models would choose better trades. It only measures. */
export function Wide() {
  const { data: s, error } = useData<Study>("/wide", 30_000);
  if (!s) return error === "Not Found" ? <Notice>The measurement of new ways to trade needs the newest engine. In Fly, open the app and choose “Deploy now”.</Notice> : null;
  const r = s.result, w = s.waits_for;
  return (
    <section className="panel">
      <div className="panel-head"><h2>Would new ways of trading do better?</h2><span className="tag">Only measures</span></div>
      <p>It tries three ideas on past days: holding longer, learning from {num(s.stocks)} large stocks instead of only ours, and using two models, one that guesses how far a price moves and one that guesses which way. It does not change any trade.</p>
      {s.running && <div role="status"><Progress label="Progress of the measurement of new ways" done={s.total ? s.done! / s.total : 0} />
        <p className="muted">{s.step ?? "Getting ready"}{s.total && s.step?.startsWith("Collecting") ? `, day ${num(s.done!)} of ${num(s.total)}` : ""}.{s.minutes_left ? ` About ${count(s.minutes_left, "minute")} to go.` : ""} It pauses while Mock or Live is trading, and goes on where it stopped.</p></div>}
      {s.error && !s.running && <Notice kind="warn">{s.error}</Notice>}
      {!s.running && w?.keys && <p className="muted">It needs real past prices from Alpaca, so it does not run with made-up prices.</p>}
      {!s.running && w?.off && <p className="muted">It is off, because “Automatic coach” is off under Capabilities.</p>}
      {!s.running && !s.error && !w && !r && <p className="muted">It starts by itself when nothing else is being learned or loaded.</p>}
      {r && <>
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
