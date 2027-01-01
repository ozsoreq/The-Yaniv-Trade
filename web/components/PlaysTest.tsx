"use client";

import { useEffect, useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import { day, dayRange } from "@/lib/format";
import { useAction } from "@/lib/hooks";
import { nameOfBrain, testOf, WHO, type Brain, type Other, type PlayResults, type PlayTestOptions } from "@/lib/plays";
import { LearningNow } from "./Learning";
import { PlayPerformance, PlayTrades } from "./PlayPerformance";
import { Failed, Head, Icon, Notice, Progress, Seg } from "./ui";

type Asked = { brain: Brain; from: string; to: string; money: number; doubled: boolean };
const QUICK: [string, number][] = [["Last month", 1], ["Last 3 months", 3], ["Last year", 12], ["Last 3 years", 36], ["All years", 0]];
const back = (to: string, months: number) => { const d = new Date(`${to}T00:00:00Z`); d.setUTCMonth(d.getUTCMonth() - months); return d.toISOString().slice(0, 10); };
const query = (a: Asked) => `start=${a.from}&end=${a.to}&money=${a.money}&doubled=${a.doubled}`;
const SLOW_MS = 150_000; // all years at once, on a small machine that is also learning

/** The model, the chart reader or the live model on any past days, in a few seconds. */
export function PlaysTest({ brain, options, tabs }: { brain: Brain; /** Of each that can be tested. An older engine does not have all of them. */ options: Partial<Record<Brain, PlayTestOptions>> & { model: PlayTestOptions }; tabs: ReactNode }) {
  const o = options[brain] ?? options.model;
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [money, setMoney] = useState(String(o.money));
  const [doubled, setDoubled] = useState(false);
  const [done, setDone] = useState<{ asked: Asked; r: PlayResults; others: Other[] } | null>(null);
  const test = useAction(), log = useAction();
  const first = o.from ?? "", last = o.to ?? "";
  useEffect(() => { if (last) { // days that were chosen stay, unless the other way of deciding cannot test them
    const can = (x: string) => x >= first && x <= last;
    setTo((x) => (can(x) ? x : last)); setFrom((x) => (can(x) ? x : back(last, 12) > first ? back(last, 12) : first));
  } }, [first, last]);
  const head = <><Head title="Test">Try each way of deciding on past days with pretend money. No order ever leaves the system, and Mock goes on undisturbed.</Head>{tabs}</>;
  if (!o.from || !o.to) return <>{head}{brain !== "model" ? <ChartsLoading v={o.learning} name={WHO[brain]} /> : <LearningNow v={o.learning} first />}</>;
  const asked: Asked = { brain, from, to, money: Number(money), doubled };
  const start = (months: number) => (months && back(last, months) > first ? back(last, months) : first);
  return (
    <>
      {head}
      <form className="panel" onSubmit={(e) => { e.preventDefault(); void test.run(async () => {
        const r = await api.get<PlayResults>(testOf(brain) + query(asked), SLOW_MS);
        setDone({ asked, r, others: [] });
        for (const b of (Object.keys(options) as Brain[]).filter((x) => x !== brain)) { // the same days decided in the other ways, to compare
          const span = options[b];
          if (!span?.from || !span.to || span.from > from || span.to < to) continue;
          const other = await api.get<PlayResults>(testOf(b) + query(asked), SLOW_MS).catch(() => null);
          if (other) setDone((d) => d && { ...d, others: [...d.others, { name: nameOfBrain(b, !!other.night), s: other.both }] });
        }
      }); }}>
        <div className="row quick" role="group" aria-label="Quick choice of days">{QUICK.map(([text, months]) => <button key={text} type="button" className="btn small" aria-pressed={from === start(months) && to === last} onClick={() => { setFrom(start(months)); setTo(last); }}>{text}</button>)}</div>
        <div className="test-form">
          <label className="field"><span>First day</span><input type="date" required min={first} max={to || last} value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label className="field"><span>Last day</span><input type="date" required min={from || first} max={last} value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <label className="field"><span>{brain === "model" ? "Pretend money that both share, $" : "Pretend money for day and night, $"}</span><input type="number" min={1000} max={1000000} step={500} required value={money} onChange={(e) => setMoney(e.target.value)} /></label>
          <div className="field"><span>Trading costs</span><Seg label="Trading costs" value={doubled ? "2" : "1"} onChange={(v) => setDoubled(v === "2")} options={[["1", "Normal"], ["2", "Doubled"]]} /></div>
        </div>
        <Failed text={test.error} />
        <div className="start rule"><button className="btn primary big" disabled={test.busy}><Icon name="play" />{test.busy ? "Testing…" : "Run test"}</button>
          <div className="small muted"><p>Any days from {day(first)} to {day(last)}. It takes a few seconds.</p></div></div>
      </form>
      {done && done.asked.brain === brain && <>
        <PlayPerformance r={done.r} brain={done.asked.brain} others={done.others} empty="No trades on these days." tools={<div className="row"><span className="small muted">{dayRange(done.r.curve[0].date, done.r.curve[done.r.curve.length - 1].date)}{done.asked.doubled && ", doubled costs"}</span>
          <button className="btn small" disabled={log.busy} title="Every day and every trade in one file" onClick={() => void log.run(() => api.download(testOf(done.asked.brain).replace("/test?", "/test/log?") + query(done.asked), `test-${done.asked.brain === "model" ? "" : `${done.asked.brain}-`}${done.asked.from}-${done.asked.to}.txt`, SLOW_MS))}>{log.busy ? "Preparing…" : "Download log"}</button></div>}
          note={done.asked.brain === "live" ? "Every year was decided by models that knew only the years before it, and each minute with only the minutes before it. But this way was picked as the best of about twenty that were tried on these same years. So expect less than this from now on." : done.asked.brain !== "model" ? "By day, every minute was decided with only the minutes before it, by rules that were chosen by looking at 2016 to 2022. At night, every year was decided by a model that knew only the years before it, but the recipe was found by people who had seen these years. So expect less than this from now on." : "Every year was decided by a model that knew only the years before it. The recipe itself was found by people who had seen these years, which makes the past look better than the future will be."} />
        <Failed text={log.error} />
        <PlayTrades trades={done.r.trades} total={done.r.both.count} />
      </>}
      {done?.asked.brain !== brain && <Notice>Pick the days and press “Run test”. You will see the profit after costs, the balance day by day, and how an index fund did in the same time.</Notice>}
    </>
  );
}

function ChartsLoading({ v, name }: { v: PlayTestOptions["learning"]; name: string }) {
  if (v.waits_for || (v.error && !v.running)) return <LearningNow v={v} first />;
  const share = v.running && v.total ? v.done! / v.total : 0;
  return (
    <section className="panel" role="status"><div className="panel-head"><h2>Loading the charts of the past</h2><span className="tag">{Math.floor(share * 100)}%</span></div>
      <Progress label="Progress of the loading" done={share} />
      <p className="muted">{v.step ?? "It starts in a moment"}. Every minute of 27 charts since 2016 is loaded once, which takes about half an hour. Then you can test any day since 2019 in seconds. {name === WHO.charts ? "Chart reading in Mock does not wait for this." : "The live model in Mock starts on the first day after that."} You can close this page.</p></section>
  );
}
