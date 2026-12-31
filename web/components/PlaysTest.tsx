"use client";

import { useEffect, useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import { day, dayRange } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import { BRAINS, type Brain, type PlayResults, type PlayStats, type PlayTestOptions } from "@/lib/plays";
import { LearningNow } from "./Learning";
import { PlayPerformance, PlayTrades } from "./PlayPerformance";
import { Failed, Head, Icon, Notice, Progress, Seg } from "./ui";

type Asked = { brain: Brain; from: string; to: string; money: number; doubled: boolean };
const QUICK: [string, number][] = [["Last month", 1], ["Last 3 months", 3], ["Last year", 12], ["Last 3 years", 36], ["All years", 0]];
const back = (to: string, months: number) => { const d = new Date(`${to}T00:00:00Z`); d.setUTCMonth(d.getUTCMonth() - months); return d.toISOString().slice(0, 10); };
const query = (a: Asked) => `start=${a.from}&end=${a.to}&money=${a.money}&doubled=${a.doubled}`;
const SLOW_MS = 150_000; // all years at once, on a small machine that is also learning

const path = (b: Brain) => (b === "model" ? "/plays/test" : "/charts/test");

/** The model or the chart reader on any past days, in a few seconds. */
export function PlaysTest({ o: model, tabs }: { o: PlayTestOptions; tabs: ReactNode }) {
  const [brain, setBrain] = useState<Brain>("model");
  const { data: charts } = useData<PlayTestOptions>("/charts/test/options", 15_000); // an older engine does not have it
  const o = brain === "charts" && charts ? charts : model;
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [money, setMoney] = useState(String(o.money));
  const [doubled, setDoubled] = useState(false);
  const [done, setDone] = useState<{ asked: Asked; r: PlayResults; other: PlayStats | null } | null>(null);
  const test = useAction(), log = useAction();
  const first = o.from ?? "", last = o.to ?? "";
  useEffect(() => { if (last) { setTo((x) => x || last); setFrom((x) => x || (back(last, 12) > first ? back(last, 12) : first)); } }, [first, last]);
  const choice = charts && (
    <section className="panel" aria-label="Who decides"><div className="panel-head"><h2>Who decides</h2><Seg label="Who decides" value={brain} onChange={(b) => { setBrain(b); setDone(null); }} options={BRAINS} /></div>
      <p className="muted">{brain === "charts" ? "Chart reading: no model. It reads highs and lows, support, resistance and shapes in 27 charts minute by minute, and trades only during the day." : "The model: what it learned from past prices picks stocks for the night, and a second strategy follows strong moves by day."}</p></section>
  );
  const head = <><Head title="Test">Try the model or chart reading on past days with pretend money. No order ever leaves the system, and Mock goes on undisturbed.</Head>{tabs}{choice}</>;
  if (!o.from || !o.to) return <>{head}{brain === "charts" ? <ChartsLoading v={o.learning} /> : <LearningNow v={o.learning} first />}</>;
  const asked: Asked = { brain, from, to, money: Number(money), doubled };
  const start = (months: number) => (months && back(last, months) > first ? back(last, months) : first);
  return (
    <>
      {head}
      <form className="panel" onSubmit={(e) => { e.preventDefault(); void test.run(async () => {
        const r = await api.get<PlayResults>(`${path(brain)}?${query(asked)}`, SLOW_MS);
        setDone({ asked, r, other: null });
        const second = brain === "model" ? charts : model; // the same days decided the other way, to compare
        if (charts && second?.from && second.to && second.from <= from && second.to >= to) {
          const other = await api.get<PlayResults>(`${path(brain === "model" ? "charts" : "model")}?${query(asked)}`, SLOW_MS).catch(() => null);
          setDone({ asked, r, other: other?.both ?? null });
        }
      }); }}>
        <div className="row quick" role="group" aria-label="Quick choice of days">{QUICK.map(([text, months]) => <button key={text} type="button" className="btn small" aria-pressed={from === start(months) && to === last} onClick={() => { setFrom(start(months)); setTo(last); }}>{text}</button>)}</div>
        <div className="test-form">
          <label className="field"><span>First day</span><input type="date" required min={first} max={to || last} value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label className="field"><span>Last day</span><input type="date" required min={from || first} max={last} value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <label className="field"><span>{brain === "model" ? "Pretend money that both share, $" : "Pretend money, $"}</span><input type="number" min={1000} max={1000000} step={500} required value={money} onChange={(e) => setMoney(e.target.value)} /></label>
          <div className="field"><span>Trading costs</span><Seg label="Trading costs" value={doubled ? "2" : "1"} onChange={(v) => setDoubled(v === "2")} options={[["1", "Normal"], ["2", "Doubled"]]} /></div>
        </div>
        <Failed text={test.error} />
        <div className="start rule"><button className="btn primary big" disabled={test.busy}><Icon name="play" />{test.busy ? "Testing…" : "Run test"}</button>
          <div className="small muted"><p>Any days from {day(first)} to {day(last)}. It takes a few seconds.</p></div></div>
      </form>
      {done && <>
        <PlayPerformance r={done.r} brain={done.asked.brain} other={done.other} empty="No trades on these days." tools={<div className="row"><span className="small muted">{dayRange(done.r.curve[0].date, done.r.curve[done.r.curve.length - 1].date)}{done.asked.doubled && ", doubled costs"}</span>
          <button className="btn small" disabled={log.busy} title="Every day and every trade in one file" onClick={() => void log.run(() => api.download(`${path(done.asked.brain)}/log?${query(done.asked)}`, `test-${done.asked.brain === "charts" ? "charts-" : ""}${done.asked.from}-${done.asked.to}.txt`, SLOW_MS))}>{log.busy ? "Preparing…" : "Download log"}</button></div>}
          note={done.asked.brain === "charts" ? "Every minute was decided with only the minutes before it. The rules were chosen by looking at 2016 to 2022, so the years from 2023 on are the more honest ones." : "Every year was decided by a model that knew only the years before it. The recipe itself was found by people who had seen these years, which makes the past look better than the future will be."} />
        <Failed text={log.error} />
        <PlayTrades trades={done.r.trades} total={done.r.both.count} />
      </>}
      {!done && <Notice>Pick the days and press “Run test”. You will see the profit after costs, the balance day by day, and how an index fund did in the same time.</Notice>}
    </>
  );
}

function ChartsLoading({ v }: { v: PlayTestOptions["learning"] }) {
  if (v.waits_for || (v.error && !v.running)) return <LearningNow v={v} first />;
  const share = v.running && v.total ? v.done! / v.total : 0;
  return (
    <section className="panel" role="status"><div className="panel-head"><h2>Loading the charts of the past</h2><span className="tag">{Math.floor(share * 100)}%</span></div>
      <Progress label="Progress of the loading" done={share} />
      <p className="muted">{v.step ?? "It starts in a moment"}. Every minute of 27 charts since 2019 is loaded once, which takes about half an hour. Then you can test any of these days in seconds. Chart reading in Mock does not wait for this. You can close this page.</p></section>
  );
}
