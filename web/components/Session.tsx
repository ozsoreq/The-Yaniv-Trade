"use client";

import Link from "next/link";
import { LivePerformance } from "./LivePerformance";
import { Records } from "./Records";
import { RunView } from "./RunView";
import { useLive, useStatus } from "./Shell";
import { FiveMinutes, PlaysLog, Strategies, TestLink } from "./Strategies";
import { LogButton, WhyNot } from "./WhyNot";
import { Head, Icon, Loading, Notice } from "./ui";
import { il, ny, usd, weekday } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { Mode, StockRow } from "@/lib/types";

const OUTSIDE: [string, string, string][] = [["tastytrade", "tastytrade", "live prices and real trading"], ["alpaca", "Alpaca", "past prices, and Mock without tastytrade"], ["telegram", "Telegram", "phone alerts"]];
const limitsOf = (trades?: number) => [
  "A loss of 1% in a day closes everything and stops trading until the next day.",
  `At most 25% of the account in one stock, 3 open positions${trades ? ` and ${trades} trades a day` : ""}.`,
  "The kill switch closes everything and stays on until you release it.",
  "Every order is checked for size, price and age before it is sent.",
];

const PROBLEM = /profile|stale|waiting for prices|database|weights/;

/** The Mock screen (pretend money) or the Live screen (real money). The engine runs one of the two at a time. */
export function Session({ mode }: { mode: Mode }) {
  const { status } = useStatus();
  const live = useLive();
  const { data: stocks } = useData<StockRow[]>("/stocks");
  if (!status) return <Loading />;
  const title = mode === "live" ? "Live" : "Mock", late = Math.round((status.delay_s ?? 0) / 60);
  const about = mode === "live" ? "Real money, on live prices." : late ? `Pretend money, on real prices that are ${late} minutes late.` : "Pretend money, on live prices.";
  if (status.mode !== mode) return <Off mode={mode} title={title} about={about} />;
  const both = mode === "paper" && status.five_minutes !== undefined && late > 0;
  if (both && !status.five_minutes) return (
    <>
      <Head title={title} actions={<><PlaysLog /><TestLink /></>}>{about} It trades by itself; you do not have to keep this page open.</Head>
      <Strategies><FiveMinutes on={false} /></Strategies>
      <Records />
    </>
  );
  const v = live.view;
  const whys = v ? Object.values(v.stocks).map((t) => t.why) : [];
  const stuck = v && !v.halted && !v.killed && whys.length > 1 && whys[0] && whys.every((w) => w === whys[0]) ? whys[0] : null;
  const symbols = v ? Object.keys(v.stocks) : stocks?.map((s) => s.symbol) ?? [];
  const always = limitsOf(status.trades_limit);
  const limits = status.live_cap && mode === "live" ? [...always, `Positions are limited to ${usd(status.live_cap.usd, 0)} each for now.`] : always;
  return (
    <>
      <Head title={title} actions={both ? <><PlaysLog /><TestLink /></> : <LogButton ch={live} status={status} />}>{about}</Head>
      {both && <><Strategies /><FiveMinutes on /><div className="row end"><LogButton ch={live} status={status} /></div></>}
      {status.running && !live.connected && <Notice kind="warn">The live connection dropped. Trading goes on without this page. Reconnecting…</Notice>}
      {status.stop_loss_off.length > 0 && <Notice kind="warn">The stop loss is off for {status.stop_loss_off.join(", ")}.</Notice>}
      {v?.halted && !v.killed && <Notice kind="bad">Trading has stopped for today: {v.halted}.</Notice>}
      {v && v.feed_silent_s >= 2 && <Notice kind="bad">{status.feed.delayed ? "Prices are arriving late, so they are not used." : `No prices for ${v.feed_silent_s} seconds.`} No new trades until they return.</Notice>}
      {late > 0 && status.feed.error && <Notice kind="bad">{status.feed.error}</Notice>}
      {late > 0 && status.running && status.speed.behind_s > 60 && <Notice>Mock is catching up with today: {Math.ceil(status.speed.behind_s / 60)} minutes to go. Every trade is still decided only on what was known at that moment.</Notice>}
      {stuck && <Notice kind={PROBLEM.test(stuck) ? "bad" : undefined}>No stock can be bought right now: {stuck}.</Notice>}
      {!late && status.running && status.speed.behind_s > 2 && <Notice kind="warn">The engine is {status.speed.behind_s} seconds behind the market.</Notice>}
      {!v && (
        <section className="panel hero"><span className="orb"><Icon name={status.running ? "live" : "moon"} size={20} /></span><div>
          <h2>{status.running ? "Waiting for the first prices" : "No trading session is running"}</h2>
          <p>{status.why_not}</p>
          <p>The market {status.now >= status.next_open ? "is open until" : "opens"} {status.now >= status.next_open ? "" : `${weekday(status.next_open)}, `}{ny(status.now >= status.next_open ? status.next_close : status.next_open, false)} New York, {il(status.now >= status.next_open ? status.next_close : status.next_open)} Israel{status.early_close ? ". It closes early that day" : ""}.</p>
          {late > 0 && <p>Mock starts {late} minutes after the open, because free prices arrive that much later. It runs by itself; you do not have to keep this page open.</p>}
          {status.job && <p>The engine is busy: {status.job.toLowerCase()}.</p>}
          </div>
          <Link className="btn primary" href="/test"><Icon name="play" />Replay a past day</Link>
        </section>
      )}
      <LivePerformance mode={mode} status={status} live={live} />
      {v && <WhyNot ch={live} />}
      {v && <RunView ch={live} symbols={symbols} />}
      {!status.running && <div className="cols">
        <section className="panel"><h2>Connections</h2><ul className="lines">{OUTSIDE.map(([k, name, use]) => <li key={k}><span><b>{name}</b><br /><span className="small muted">Used for {use}</span></span>
          <span className={`tag ${status.connections[k] ? "good" : ""}`}>{status.connections[k] ? "Connected" : "Not set up"}</span></li>)}</ul></section>
        <section className="panel"><h2>Limits that are always on</h2><ul className="check-list">{limits.map((x) => <li key={x}><Icon name="control" color="var(--ink-3)" /><span>{x}</span></li>)}</ul></section>
      </div>}
      {both && <Records />}
    </>
  );
}

/** The screen of the mode that the engine is not in: why, and what it did before. */
function Off({ mode, title, about }: { mode: Mode; title: string; about: string }) {
  const { status } = useStatus();
  return (
    <>
      <Head title={title}>{about}</Head>
      <section className="panel hero"><span className="orb"><Icon name="moon" size={20} /></span><div>
        <h2>{mode === "live" ? "Real money is off" : "Mock is paused while real money is on"}</h2>
        <p>{mode === "live" ? "It unlocks after gates 1 to 4 have passed on real prices. Until then the engine only uses pretend money." : "The engine runs one of the two at a time. You can return to mock on the Control screen."}</p></div>
        <Link className="btn primary" href="/control">{mode === "live" ? "See what is missing" : "Open Control"}</Link>
      </section>
      <LivePerformance mode={mode} status={status!} live={null} />
    </>
  );
}
