"use client";

import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import { count, day, dayMonth, hourInIsrael, il, ny, nyDay, num, price, signed, tone, usd } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import { brainOf, brainsOf, nameOfBrain, PATH, resultsOf, type Brain, type Other, type Play, type PlayResults, type Plays } from "@/lib/plays";
import { ChartReading } from "./ChartReading";
import { LearningNow } from "./Learning";
import { LiveModel } from "./LiveModel";
import { MoneyDialog } from "./MoneyDialog";
import { OwnValues } from "./OwnValues";
import { PlayPerformance, PlayTrades } from "./PlayPerformance";
import { useStatus } from "./Shell";
import { Failed, Icon, Info, Notice, Seg } from "./ui";
import { WhoDecides } from "./WhoDecides";

type Period = "0" | "30" | "90" | "all";

/** The day strategy and the night strategy in Mock: what they do now, and how they did. */
export function Strategies({ children }: { children?: ReactNode }) {
  const { status } = useStatus();
  const { data: p, error, reload } = useData<Plays>("/plays", 10_000);
  if (!p) return error === "Not Found" ? <Notice kind="warn">The engine still runs an older version without the day and night strategies. In Fly, open the app and choose “Deploy now”.</Notice> : <Failed text={error} />;
  if (!p.on && !p.learning.waits_for?.keys) return null;
  const today = status ? nyDay(status.now) : "";
  const brain = brainOf(p), own = p.report && <OwnValues rows={p.report.own} brain={brain} newest={p.report.newest} />;
  if (p.on && brain === "charts") return <><BrainPanel p={p} reload={reload} /><ChartReading by={p.by} night={(night) => <NightCard p={{ ...p, night }} today={today} />} />{own}<PlayResultsPanel p={p} /></>;
  if (p.on && brain === "live") return <><BrainPanel p={p} reload={reload} /><LiveModel night={(night) => <NightCard p={{ ...p, night }} today={today} />} /><PlayResultsPanel p={p} /></>;
  return (
    <>
      {p.on && (p.brain ? <BrainPanel p={p} reload={reload} /> : <Notice>Chart reading is a second way of deciding that you can choose here. The engine does not have it yet: in Fly, open the app and choose “Deploy now”.</Notice>)}
      {p.error && <Notice kind="warn">{p.error}</Notice>}
      {!p.ready && <LearningNow v={p.learning} first />}
      {p.on && <MoneyPanel p={p} reload={reload} />}
      {p.on && <div className="cols">
        <NightCard p={p} today={today} />
        <DayCard p={p} />
      </div>}
      {p.on && own}
      {p.on && <PlayResultsPanel p={p} />}
      {children}
    </>
  );
}

/** Who decides in Mock. All trade every day, so the same day can be seen in each way. */
function BrainPanel({ p, reload }: { p: Plays; reload: () => Promise<void> }) {
  const { reload: status } = useStatus();
  const { run, busy, error } = useAction();
  return (
    <>
      <WhoDecides brain={brainOf(p)} brains={brainsOf(p)} by={p.by} onChange={(brain) => { if (!busy && brain !== brainOf(p)) void run(async () => { await api.post("/plays/brain", { brain }); await Promise.all([reload(), status()]); }); }}>
        <p className="muted">Each choice has pretend money of its own and trades every day, whichever you look at. So you can switch at any time and compare them on the very same day.</p>
        <Failed text={error} />
      </WhoDecides>
    </>
  );
}

/** The numbers for a period, and the trades. */
export function PlayResultsPanel({ p }: { p: Plays | null }) {
  const { status } = useStatus();
  const [period, setPeriod] = useState<Period>("all");
  const start = period === "all" ? "" : `start=${nyDay((status?.now ?? Date.now() / 1000) - Number(period) * 86400)}`;
  const brain = brainOf(p), model = brain === "model";
  const { data: r, error } = useData<PlayResults>(resultsOf(brain) + start, 30_000);
  const { data: others } = useOthers(brainsOf(p).filter((b) => b !== brain), start);
  return (
    <>
      {error && !r && <Failed text={error} />}
      <PlayPerformance r={r} brain={brain} others={others} open={model && p?.day.open.length ? p.day.open.reduce((s, x) => s + x.pnl, 0) : null} tools={<Seg label="Period" value={period} onChange={setPeriod} options={[["0", "Today"], ["30", "30 days"], ["90", "90 days"], ["all", "All"]]} />}
        empty={!r ? "Loading…" : period === "0" ? "No finished trades today yet." : "No finished trades yet. The numbers fill in with the first one. To see numbers now, run a test on past days on the Test screen."} />
      {r && <PlayTrades trades={r.trades} total={r.both.count} />}
    </>
  );
}

/** What the other ways of deciding made in the same period. */
function useOthers(brains: Brain[], start: string) {
  const [data, set] = useState<Other[]>([]);
  const key = brains.join() + start;
  useEffect(() => {
    let on = true;
    const load = () => void Promise.all(brains.map((b) => api.get<PlayResults>(resultsOf(b) + start).then((r) => ({ name: nameOfBrain(b, !!r.night), s: r.both }), () => null))).then((x) => { if (on) set(x.filter((o) => o !== null)); });
    load();
    const t = setInterval(load, 60_000);
    return () => { on = false; clearInterval(t); };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  return { data };
}

/** The Results screen in Mock, for any of them. */
export function MockResults() {
  const { data: p, error, reload } = useData<Plays>("/plays", 30_000);
  if (!p) return <Failed text={error} />;
  return <>{p.brain && <BrainPanel p={p} reload={reload} />}<PlayResultsPanel p={p} /></>;
}

/** The money that both strategies share, and where it is right now. */
function MoneyPanel({ p, reload }: { p: Plays; reload: () => Promise<void> }) {
  const [asking, setAsking] = useState(false);
  if (!p.pot) return <Notice kind="warn">The engine still runs the version in which each strategy has money of its own. In Fly, open the app and choose “Deploy now” to let them share it.</Notice>;
  const { money, began, night, day: byDay } = p.pot;
  const change = money - began, open = p.day.open.reduce((s, x) => s + x.pnl, 0);
  return (
    <section className="panel" aria-label="Money">
      <div className="panel-head"><h2>Money <Info label="How both strategies share the money"><p>Both strategies use the same pretend money, one after the other. In the morning the night strategy sells its stocks, and the day strategy can use all of the money. A quarter of an hour before the close the day strategy ends, and the night strategy can use all of it.</p><p>No dollar is ever used twice at the same time, and nothing is ever borrowed. What one earns or loses, both have more or less of.</p></Info></h2>
        <button className="btn small" onClick={() => setAsking(true)}>Set money</button></div>
      <div><b className="play-money">{usd(money)}</b><br /><span className="small muted">Pretend money for both strategies. <span className={tone(change)}>{signed(change)}</span> since it started with {usd(began, 0)}</span></div>
      <dl className="facts thirds">
        <div><dt>In stocks overnight</dt><dd>{usd(night)}</dd></div>
        <div><dt>In trades of the day</dt><dd>{usd(byDay)}{p.day.open.length > 0 && <> <span className={tone(open)}>{signed(open)}</span></>}</dd></div>
        <div><dt>Free</dt><dd>{usd(Math.max(0, money - night - byDay))}</dd></div>
      </dl>
      {asking && <MoneyDialog title="Pretend money for both strategies" path="/plays/money" about="Both strategies start again with this amount, and the numbers count from here. What they hold now is let go without a result. Older trades stay in the log." money={began} onClose={() => setAsking(false)} done={reload} />}
    </section>
  );
}

function Card({ play, title, state, good, about, made, info, children }: { play: Play; title: string; state: string; good: boolean; about: string; made: number | undefined; info: ReactNode; children: ReactNode }) {
  return (
    <section className="panel play" aria-label={title}>
      <div className="panel-head"><h2>{title} <Info label={`How the ${play} strategy works`}>{info}</Info></h2><span className={`tag ${good ? "good" : ""}`}>{state}</span></div>
      <p className="muted">{about}</p>
      {made !== undefined && <div><b className={`play-money ${tone(made)}`}>{signed(made)}</b><br /><span className="small muted">Made so far with finished trades, after costs</span></div>}
      {children}
    </section>
  );
}

/** "16:00 New York, 23:00 Israel" for a day of trading. */
const at = (d: string, clock: string) => `${clock} New York, ${hourInIsrael([d], clock).slice(0, 2)}:${clock.slice(3)} Israel`;

function NightCard({ p, today }: { p: Plays; today: string }) {
  const { holding: h, picked, made } = p.night;
  const d = h?.day ?? picked?.day ?? (today || nyDay(Date.now() / 1000));
  const spent = h ? h.stocks.reduce((s, x) => s + x.qty * x.price, 0) : 0;
  const now = h ?? picked, share = now?.share ?? 1;
  const why = [(now?.weak ?? share < 1) && "is below its average of 200 days", now?.wild && "swings more than usual"].filter(Boolean).join(" and ");
  return (
    <Card play="night" title="Night strategy" made={made} good={!!h} state={h ? `Holds ${count(h.stocks.length, "stock")}` : picked ? "Has chosen" : p.ready ? "Waits for the close" : "Still learning"}
      about={`Buys ${p.by ? "the best 10 to 20" : p.report?.model?.stocks ?? 30} stocks just before the market closes and sells them right after it opens the next trading day. Both happen while the market is open.`}
      info={<><p>Much of what stocks earn happens between the close and the next open. Every evening a model ranks about a thousand stocks by what similar stocks did over past nights.{p.by === "lean" && " On top of it, each stock has weights of its own, learned again every day from its own nights, because the same signal does not mean the same for every stock."} The best of them get the same money each.</p><p>It uses less money when the market is risky: half while the market is below its average of 200 days, and less the more it swings compared with what is usual.{p.by && " With less money it also buys fewer stocks, so that only the best ones are left."}</p></>}>
      {h ? <>
        <p>Bought on {day(h.day)} at the close ({at(h.day, "16:00")}) for {usd(spent, 0)}. It sells at the next open, 09:30 New York.</p>
        <ul className="names" aria-label="Stocks it holds">{h.stocks.map((x) => <li key={x.symbol} title={`${num(x.qty)} at ${price(x.price)}`}>{x.symbol}</li>)}</ul></>
        : picked ? <><p>Out of {num(picked.ranked)} stocks it chose these on {day(picked.day)}. It buys them at the closing price.</p><ul className="names" aria-label="Stocks it chose">{picked.best.map((x) => <li key={x.symbol} title={x.own ? `Most in favor, by its own weights: ${x.own}` : undefined}>{x.symbol}</li>)}</ul></>
          : <p>{p.ready ? p.by === "lean" ? `It chooses a quarter of an hour before the close: ${at(d, "15:45")}.` : `It chooses ten minutes before the close: ${at(d, "15:50")}.` : "It starts on the first evening after the learning is done."}</p>}
      {share < 1 && <Notice>The market {why}, so it uses {Math.round(share * 100)}% of the money. The rest stays out.</Notice>}
      <Late s={p.delay_s} />
    </Card>
  );
}

function DayCard({ p }: { p: Plays }) {
  const { open, seen, markets, made, over, today } = p.day;
  const rows = Object.entries(seen);
  return (
    <Card play="day" title="Day strategy" made={made} good={open.length > 0} state={!p.ready ? "Still learning" : open.length ? `${count(open.length, "open trade")}` : rows.length && !over ? "Watching" : "Waits for the open"}
      about="Buys funds and stocks that rise unusually strongly, and sells all of them a quarter of an hour before the market closes."
      info={<><p>It knows how far each market usually is from its opening price at every time of day. When one rises clearly further, it buys it, because strong moves tend to go on for the rest of the day. So each market has a line of its own, and it moves every day.</p><p>It looks every half hour, and leaves when the move fades, and in any case at 15:45 New York time. It only buys, and never sells borrowed shares.</p><p>Each trade gets a quarter of the money, or what is still free. Which markets it trades is chosen once a year from the years before.</p></>}>
      {rows.length > 0 ? <div className="scroll"><table className="fold three"><thead><tr><th>Market</th><th className="n">Price</th><th className="n">Buys above</th><th className="n">Now</th></tr></thead>
        <tbody>{rows.map(([s, x]) => { const mine = open.find((o) => o.symbol === s); return <tr key={s}><td><b>{s}</b></td><td className="n" data-k="Price">{price(x.price)}</td><td className="n" data-k="Buys above">{x.up === null ? "–" : price(x.up)}</td>
          <td className="n corner">{mine ? <span title={`${mine.side === "long" ? "Bought" : "Sold short"} ${num(mine.qty)} at ${price(mine.entry_price)}, ${ny(mine.entry_ts, false)} New York, ${il(mine.entry_ts)} Israel`}>{mine.side === "long" ? "Bought" : "Short"} <b className={tone(mine.pnl)}>{signed(mine.pnl)}</b></span> : <span className="muted">Nothing</span>}</td></tr>; })}</tbody></table></div>
        : <p>{!p.ready ? "It starts on the first morning after the learning is done." : over && today ? `Done for ${dayMonth(today)}. It goes on at the next open.` : "It starts when the market opens, 09:30 New York."}{markets.length > 0 && ` It trades ${markets.join(", ")}.`}</p>}
      <Late s={p.delay_s} />
    </Card>
  );
}

const Late = ({ s }: { s: number }) => (s ? <p className="tiny">Free prices arrive {Math.round(s / 60)} minutes late, so everything shows up here {Math.round(s / 60)} minutes after it happened. The prices of the trades are those of the right moment.</p> : null);

/** The older way of trading, which is off unless somebody turns it on. */
export function FiveMinutes({ on }: { on: boolean }) {
  const { reload } = useStatus();
  const { run, busy, error } = useAction();
  return (
    <section className="panel"><div className="panel-head"><h2>Five-minute trades of the older model</h2>
        <label className="switch"><input type="checkbox" checked={on} disabled={busy} onChange={(e) => void run(async () => { await api.post("/five-minutes", { on: e.target.checked }); await reload(); })} /><i aria-hidden /><span>{on ? "On" : "Off"}</span></label></div>
      <p className="muted">The older way: many trades a day in twenty stocks, each held for some minutes. {on ? "It trades with pretend money of its own, and its numbers are below." : "It is off, because its trades lost money before costs, and the costs came on top. The choices above replace it."}</p>
      <Failed text={error} />
    </section>
  );
}

export function PlaysLog() {
  const { run, busy, error } = useAction();
  const save = async () => { // asked at the click, because the choice may have changed a moment ago
    const brain = brainOf(await api.get<Plays>("/plays"));
    await api.download(`${PATH[brain]}/log`, `mock-log-${brain === "model" ? "" : `${brain}-`}${nyDay(Date.now() / 1000)}.txt`);
  };
  return <>{error && <span className="small down" role="alert"><Icon name="warn" size={14} /> {error}</span>}
    <button className="btn" disabled={busy} title="Every trade of what you look at and what the engine said, in one file. Send it to Claude when something looks wrong." onClick={() => void run(save)}>{busy ? "Preparing…" : "Download log"}</button></>;
}

export const TestLink = () => <Link className="btn" href="/test"><Icon name="play" />Test past days</Link>;
