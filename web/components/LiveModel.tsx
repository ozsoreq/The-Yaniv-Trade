"use client";

import { useState, type ReactNode } from "react";
import { count, dayMonth, il, num, ny, pct, price, signedPct, tone } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { LiveNow, Plays } from "@/lib/plays";
import { Failed, Info, Notice } from "./ui";
import { OpenNow, TodayChart, WayMoney } from "./WayParts";

const FEW = 8;

/** The live model in Mock: its money, what it expects of each market for the next hour, and what it bought. */
export function LiveModel({ night }: { /** How the nights of its money are shown. */ night: (n: Plays["night"]) => ReactNode }) {
  const { data: c, error, reload } = useData<LiveNow>("/live-model", 5_000);
  const [picked, pick] = useState<string | null>(null);
  if (!c) return <Failed text={error} />;
  const late = Math.round(c.delay_s / 60);
  return (
    <>
      {c.error && <Notice kind="warn">{c.error}</Notice>}
      {!c.learned_before && <Notice>The live model is still learning from past prices. It starts to trade on the first day after that. At night its money already works in the night strategy.</Notice>}
      <div className="cols"><WayMoney c={c} name="the live model" path="/live-model" reload={reload} /><Expects c={c} pick={pick} /></div>
      {c.night && night(c.night)}
      <TodayChart c={c} path="/live-model" market={picked ?? c.open[0]?.symbol ?? "QQQ"} pick={pick}>
        {c.speed && <p className="tiny">It looked {count(c.speed.decisions, "time")} today. One look at all {c.markets.length} markets usually takes {num(c.speed.usual_ms, 1)} milliseconds.{late > 0 && ` The free prices themselves arrive ${late} minutes late. Trades still get the price of the right moment.`}</p>}
      </TodayChart>
      <OpenNow c={c} pick={pick} />
    </>
  );
}

function Expects({ c, pick }: { c: LiveNow; pick: (m: string) => void }) {
  const [all, setAll] = useState(false);
  const held = new Set(c.open.map((x) => x.symbol)), done = c.finished + c.open.length;
  const state = !c.learned_before ? "Still learning" : !c.today ? "Waits for the open" : c.over ? "Done for today" : c.open.length ? count(c.open.length, "open trade") : "Watching";
  return (
    <section className="panel play" aria-label="What the live model expects">
      <div className="panel-head"><h2>What it expects of the next hour <Info label="How the live model decides"><p>Every ten minutes the model looks at {c.markets.length} markets and says how much it expects each one to rise in the next hour. It knows the price and the volume of today, and the days before.</p><p>It buys a market only when it expects at least twice what buying and selling it costs. It sells when it expects no further rise, and everything a quarter of an hour before the close. It only buys.</p><p>There are three clocks, ten minutes apart, each with a third of the money and at most {c.each} markets. So one unlucky minute does not decide everything.</p><p>At the start of every month it learns again from all days since 2016. It is right only slightly more often than chance, so single trades say little.</p></Info></h2><span className={`tag ${c.open.length ? "good" : ""}`}>{state}</span></div>
      {c.looked ? <><p className="muted">It looked at {ny(c.looked, false)} New York, {il(c.looked)} Israel.</p>
        <div className="scroll"><table className="fold three"><thead><tr><th>Market</th><th className="n">Today</th><th className="n">Expects</th><th className="n">Buys from</th><th className="n">Now</th></tr></thead>
          <tbody>{(all ? c.expects : c.expects.slice(0, FEW)).map((x) => <tr key={x.market}><td><button className="link" title={price(x.price)} onClick={() => pick(x.market)}>{x.market}</button></td><td className={`n ${tone(x.change_pct ?? 0)}`} data-k="Today">{x.change_pct === null ? "–" : signedPct(x.change_pct)}</td>
            <td className="n strong" data-k="Expects">{signedPct(x.expects_pct, 3)}</td><td className="n" data-k="Buys from">{pct(x.needs_pct, 3)}</td><td className="n corner">{held.has(x.market) ? "Bought" : <span className="muted">Nothing</span>}</td></tr>)}</tbody></table></div>
        {c.expects.length > FEW && <button className="link" onClick={() => setAll(!all)}>{all ? "Show only the best" : `Show all ${c.expects.length} markets`}</button>}</>
        : <p>{c.learned_before ? "Its first look is at 10:00 New York, half an hour after the open. Then it looks every ten minutes until 15:15." : "It can say something once it has learned."}</p>}
      {c.today && <p className="small muted">{done ? `${count(done, "trade")} on ${dayMonth(c.today)}${c.open.length ? `, ${num(c.finished)} of them over` : ""}.` : "No trade yet today."}</p>}
    </section>
  );
}
