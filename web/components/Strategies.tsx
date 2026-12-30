"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import { count, day, dayMonth, hourInIsrael, il, ny, nyDay, num, price, signed, tone, usd } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import type { Play, PlayResults, Plays } from "@/lib/plays";
import { LearningNow } from "./Learning";
import { PlayPerformance, PlayTrades } from "./PlayPerformance";
import { useStatus } from "./Shell";
import { Dialog, Failed, Icon, Info, Notice, Seg } from "./ui";

type Period = "0" | "30" | "90" | "all";

/** The day strategy and the night strategy in Mock: what they do now, and how they did. */
export function Strategies({ children }: { children?: ReactNode }) {
  const { status } = useStatus();
  const { data: p, error, reload } = useData<Plays>("/plays", 10_000);
  if (!p) return error === "Not Found" ? <Notice kind="warn">The engine still runs an older version without the day and night strategies. In Fly, open the app and choose “Deploy now”.</Notice> : <Failed text={error} />;
  if (!p.on && !p.learning.waits_for?.keys) return null;
  const today = status ? nyDay(status.now) : "";
  return (
    <>
      {p.error && <Notice kind="warn">{p.error}</Notice>}
      {!p.ready && <LearningNow v={p.learning} first />}
      {p.on && <div className="cols">
        <NightCard p={p} today={today} reload={reload} />
        <DayCard p={p} reload={reload} />
      </div>}
      {p.on && <PlayResultsPanel p={p} />}
      {children}
    </>
  );
}

/** The numbers of both strategies for a period, and their trades. */
export function PlayResultsPanel({ p }: { p: Plays | null }) {
  const { status } = useStatus();
  const [period, setPeriod] = useState<Period>("all");
  const start = period === "all" ? "" : `?start=${nyDay((status?.now ?? Date.now() / 1000) - Number(period) * 86400)}`;
  const { data: r, error } = useData<PlayResults>(`/plays/results${start}`, 30_000);
  return (
    <>
      {error && !r && <Failed text={error} />}
      <PlayPerformance r={r} open={p?.day.open.length ? p.day.open.reduce((s, x) => s + x.pnl, 0) : null} tools={<Seg label="Period" value={period} onChange={setPeriod} options={[["0", "Today"], ["30", "30 days"], ["90", "90 days"], ["all", "All"]]} />}
        empty={!r ? "Loading…" : period === "0" ? "No finished trades today yet." : "No finished trades yet. The numbers fill in with the first one. To see numbers now, run a test on past days on the Test screen."} />
      {r && <PlayTrades trades={r.trades} total={r.both.count} />}
    </>
  );
}

function Card({ play, title, state, good, about, money, began, info, reload, children }: { play: Play; title: string; state: string; good: boolean; about: string; money: number; began: number; info: ReactNode; reload: () => Promise<void>; children: ReactNode }) {
  const [asking, setAsking] = useState(false);
  const change = money - began;
  return (
    <section className="panel play" aria-label={title}>
      <div className="panel-head"><h2>{title} <Info label={`How the ${play} strategy works`}>{info}</Info></h2><span className={`tag ${good ? "good" : ""}`}>{state}</span></div>
      <p className="muted">{about}</p>
      <div className="row between"><div><b className="play-money">{usd(money)}</b><br /><span className="small muted">Pretend money. <span className={tone(change)}>{signed(change)}</span> since it started with {usd(began, 0)}</span></div>
        <button className="btn small" onClick={() => setAsking(true)}>Set money</button></div>
      {children}
      {asking && <MoneyDialog play={play} title={title} money={began} onClose={() => setAsking(false)} done={reload} />}
    </section>
  );
}

function MoneyDialog({ play, title, money, onClose, done }: { play: Play; title: string; money: number; onClose: () => void; done: () => Promise<void> }) {
  const [value, set] = useState(String(money));
  const { run, error, busy } = useAction();
  return (
    <Dialog title={`Pretend money of the ${title.toLowerCase()}`} onClose={onClose}>
      <form className="stack" onSubmit={async (e) => { e.preventDefault(); if (await run(async () => { await api.post(`/plays/${play}/money`, { money: Number(value) }); await done(); })) onClose(); }}>
        <p>The strategy starts again with this amount, and its numbers count from here. What it holds now is let go without a result. Older trades stay in the log.</p>
        <label className="field"><span>Amount, $</span><input type="number" min={1000} max={1000000} step={500} required value={value} data-first onChange={(e) => set(e.target.value)} /></label>
        <p className="tiny">{play === "night" ? "Below about $10,000 many shares are too expensive for its part, so it holds fewer stocks." : "Below about $10,000 some funds are too expensive for one share, so it trades fewer of them."}</p>
        <Failed text={error} />
        <div className="row end"><button className="btn primary" disabled={busy}>Start again with this money</button></div>
      </form>
    </Dialog>
  );
}

/** "16:00 New York, 23:00 Israel" for a day of trading. */
const at = (d: string, clock: string) => `${clock} New York, ${hourInIsrael([d], clock).slice(0, 2)}:${clock.slice(3)} Israel`;

function NightCard({ p, today, reload }: { p: Plays; today: string; reload: () => Promise<void> }) {
  const { holding: h, picked, money, began } = p.night;
  const d = h?.day ?? picked?.day ?? (today || nyDay(Date.now() / 1000));
  const spent = h ? h.stocks.reduce((s, x) => s + x.qty * x.price, 0) : 0;
  const share = h?.share ?? picked?.share ?? 1;
  return (
    <Card play="night" title="Night strategy" money={money} began={began} reload={reload} good={!!h} state={h ? `Holds ${count(h.stocks.length, "stock")}` : picked ? "Has chosen" : p.ready ? "Waits for the close" : "Still learning"}
      about={`Buys ${p.report?.model?.stocks ?? 30} stocks just before the market closes and sells them right after it opens the next trading day. Both happen while the market is open.`}
      info={<><p>Much of what stocks earn happens between the close and the next open. Every evening a model of decision trees ranks about a thousand stocks by what similar stocks did over past nights. The best of them get the same money each.</p><p>When the market is below its average of 200 days, it only uses half of the money.</p></>}>
      {h ? <>
        <p>Bought on {day(h.day)} at the close ({at(h.day, "16:00")}) for {usd(spent, 0)}. It sells at the next open, 09:30 New York.</p>
        <ul className="names" aria-label="Stocks it holds">{h.stocks.map((x) => <li key={x.symbol} title={`${num(x.qty)} at ${price(x.price)}`}>{x.symbol}</li>)}</ul></>
        : picked ? <><p>Out of {num(picked.ranked)} stocks it chose these on {day(picked.day)}. It buys them at the closing price.</p><ul className="names" aria-label="Stocks it chose">{picked.best.map((x) => <li key={x.symbol}>{x.symbol}</li>)}</ul></>
          : <p>{p.ready ? `It chooses ten minutes before the close: ${at(d, "15:50")}.` : "It starts on the first evening after the learning is done."}</p>}
      {share < 1 && <Notice>The market is below its average of 200 days, so it uses half of its money.</Notice>}
      <Late s={p.delay_s} />
    </Card>
  );
}

function DayCard({ p, reload }: { p: Plays; reload: () => Promise<void> }) {
  const { open, seen, markets, money, began, over, today } = p.day;
  const rows = Object.entries(seen);
  return (
    <Card play="day" title="Day strategy" money={money} began={began} reload={reload} good={open.length > 0} state={!p.ready ? "Still learning" : open.length ? `${count(open.length, "open trade")}` : rows.length && !over ? "Watching" : "Waits for the open"}
      about="Follows unusually strong moves of up to eight funds and stocks, up or down, and ends every day with nothing."
      info={<><p>It knows how far each market usually is from its opening price at every time of day. When one goes clearly further, it joins the move, because strong moves tend to go on until the close.</p><p>It looks every half hour, and leaves when the move fades or the day ends. When a price falls below its lower line, it sells borrowed shares, to earn from the fall.</p><p>Which markets it trades is chosen once a year from the years before.</p></>}>
      {rows.length > 0 ? <div className="scroll"><table className="fold three"><thead><tr><th>Market</th><th className="n">Price</th><th className="n">Buys above</th><th className="n">Sells below</th><th className="n">Now</th></tr></thead>
        <tbody>{rows.map(([s, x]) => { const mine = open.find((o) => o.symbol === s); return <tr key={s}><td><b>{s}</b></td><td className="n" data-k="Price">{price(x.price)}</td><td className="n" data-k="Buys above">{x.up === null ? "–" : price(x.up)}</td><td className="n" data-k="Sells below">{x.down === null ? "–" : price(x.down)}</td>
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
    <section className="panel"><div className="panel-head"><h2>Five-minute trades</h2>
        <label className="switch"><input type="checkbox" checked={on} disabled={busy} onChange={(e) => void run(async () => { await api.post("/five-minutes", { on: e.target.checked }); await reload(); })} /><i aria-hidden /><span>{on ? "On" : "Off"}</span></label></div>
      <p className="muted">The older way: many trades a day in twenty stocks, each held for some minutes. {on ? "It trades with pretend money of its own, and its numbers are below." : "It is off, because its trades lost money before costs, and the costs came on top. Both strategies above replace it."}</p>
      <Failed text={error} />
    </section>
  );
}

export function PlaysLog() {
  const { run, busy, error } = useAction();
  return <>{error && <span className="small down" role="alert"><Icon name="warn" size={14} /> {error}</span>}
    <button className="btn" disabled={busy} title="Every trade of both strategies and what the engine said, in one file. Send it to Claude when something looks wrong." onClick={() => void run(() => api.download("/plays/log", `mock-log-${nyDay(Date.now() / 1000)}.txt`))}>{busy ? "Preparing…" : "Download log"}</button></>;
}

export const TestLink = () => <Link className="btn" href="/test"><Icon name="play" />Test past days</Link>;
