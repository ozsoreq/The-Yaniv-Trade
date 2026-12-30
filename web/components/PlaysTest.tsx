"use client";

import { useEffect, useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import { day, dayRange } from "@/lib/format";
import { useAction } from "@/lib/hooks";
import type { PlayResults, PlayTestOptions } from "@/lib/plays";
import { LearningNow } from "./Learning";
import { PlayPerformance, PlayTrades } from "./PlayPerformance";
import { Failed, Head, Icon, Notice, Seg } from "./ui";

type Asked = { from: string; to: string; money: number; doubled: boolean };
const QUICK: [string, number][] = [["Last month", 1], ["Last 3 months", 3], ["Last year", 12], ["Last 3 years", 36], ["All years", 0]];
const back = (to: string, months: number) => { const d = new Date(`${to}T00:00:00Z`); d.setUTCMonth(d.getUTCMonth() - months); return d.toISOString().slice(0, 10); };
const query = (a: Asked) => `start=${a.from}&end=${a.to}&money=${a.money}&doubled=${a.doubled}`;
const SLOW_MS = 150_000; // all years at once, on a small machine that is also learning

/** Both strategies on any past days, in a few seconds. */
export function PlaysTest({ o, tabs }: { o: PlayTestOptions; tabs: ReactNode }) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [money, setMoney] = useState(String(o.money));
  const [doubled, setDoubled] = useState(false);
  const [done, setDone] = useState<{ asked: Asked; r: PlayResults } | null>(null);
  const test = useAction(), log = useAction();
  const first = o.from ?? "", last = o.to ?? "";
  useEffect(() => { if (last) { setTo((x) => x || last); setFrom((x) => x || (back(last, 12) > first ? back(last, 12) : first)); } }, [first, last]);
  if (!o.from || !o.to) return <><Head title="Test">Try both strategies on past days with pretend money.</Head>{tabs}<LearningNow v={o.learning} first /></>;
  const asked: Asked = { from, to, money: Number(money), doubled };
  const start = (months: number) => (months && back(last, months) > first ? back(last, months) : first);
  return (
    <>
      <Head title="Test">Try both strategies on past days with pretend money. No order ever leaves the system, and Mock goes on undisturbed.</Head>
      {tabs}
      <form className="panel" onSubmit={(e) => { e.preventDefault(); void test.run(async () => setDone({ asked, r: await api.get<PlayResults>(`/plays/test?${query(asked)}`, SLOW_MS) })); }}>
        <div className="row quick" role="group" aria-label="Quick choice of days">{QUICK.map(([text, months]) => <button key={text} type="button" className="btn small" aria-pressed={from === start(months) && to === last} onClick={() => { setFrom(start(months)); setTo(last); }}>{text}</button>)}</div>
        <div className="test-form">
          <label className="field"><span>First day</span><input type="date" required min={first} max={to || last} value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label className="field"><span>Last day</span><input type="date" required min={from || first} max={last} value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <label className="field"><span>Pretend money for each strategy, $</span><input type="number" min={1000} max={1000000} step={500} required value={money} onChange={(e) => setMoney(e.target.value)} /></label>
          <div className="field"><span>Trading costs</span><Seg label="Trading costs" value={doubled ? "2" : "1"} onChange={(v) => setDoubled(v === "2")} options={[["1", "Normal"], ["2", "Doubled"]]} /></div>
        </div>
        <Failed text={test.error} />
        <div className="start rule"><button className="btn primary big" disabled={test.busy}><Icon name="play" />{test.busy ? "Testing…" : "Run test"}</button>
          <div className="small muted"><p>Any days from {day(first)} to {day(last)}. It takes a few seconds.</p></div></div>
      </form>
      {done && <>
        <PlayPerformance r={done.r} empty="No trades on these days." tools={<div className="row"><span className="small muted">{dayRange(done.r.curve[0].date, done.r.curve[done.r.curve.length - 1].date)}{done.asked.doubled && ", doubled costs"}</span>
          <button className="btn small" disabled={log.busy} title="Every day and every trade in one file" onClick={() => void log.run(() => api.download(`/plays/test/log?${query(done.asked)}`, `test-${done.asked.from}-${done.asked.to}.txt`, SLOW_MS))}>{log.busy ? "Preparing…" : "Download log"}</button></div>}
          note="Every year was decided by a model that knew only the years before it. The recipe itself was found by people who had seen these years, which makes the past look better than the future will be." />
        <Failed text={log.error} />
        <PlayTrades trades={done.r.trades} total={done.r.both.count} />
      </>}
      {!done && <Notice>Pick the days and press “Run test”. You will see the profit after costs, the balance day by day, and how an index fund did in the same time.</Notice>}
    </>
  );
}
