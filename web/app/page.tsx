"use client";

import Link from "next/link";
import { LivePerformance } from "@/components/LivePerformance";
import { RunView } from "@/components/RunView";
import { useLive, useStatus } from "@/components/Shell";
import { Icon, Loading, Notice } from "@/components/ui";
import { il, ny, usd, weekday } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { StockRow } from "@/lib/types";

const OUTSIDE: [string, string, string][] = [["tastytrade", "tastytrade", "live prices and trading"], ["alpaca", "Alpaca", "past prices for testing"], ["telegram", "Telegram", "phone alerts"]];

export default function Live() {
  const { status } = useStatus();
  const live = useLive();
  const { data: stocks } = useData<StockRow[]>("/stocks");
  if (!status) return <Loading />;
  const v = live.view;
  const symbols = v ? Object.keys(v.stocks) : stocks?.map((s) => s.symbol) ?? [];
  return (
    <>
      <div className="head"><div><h1>Live</h1><p className="muted">{status.mode === "live" ? "Trading with real money." : "Paper trading: live prices, pretend money."}</p></div></div>
      {status.running && !live.connected && <Notice kind="warn">The live connection dropped. Trading goes on without this page. Reconnecting…</Notice>}
      {status.stop_loss_off.length > 0 && <Notice kind="warn">The stop loss is off for {status.stop_loss_off.join(", ")}.</Notice>}
      {v?.halted && !v.killed && <Notice kind="bad">Trading has stopped for today: {v.halted}.</Notice>}
      {v && v.feed_silent_s >= 2 && <Notice kind="bad">{status.feed.delayed ? "Prices are arriving late, so they are not used." : `No prices for ${v.feed_silent_s} seconds.`} No new trades until they return.</Notice>}
      {status.running && status.speed.behind_s > 2 && <Notice kind="warn">The engine is {status.speed.behind_s} seconds behind the market.</Notice>}
      {!v && (
        <section className="panel hero"><span className="orb"><Icon name={status.running ? "live" : "moon"} size={22} /></span><div>
          <h2>{status.running ? "Waiting for the first prices" : "No trading session is running"}</h2>
          <p>{status.why_not}</p>
          <p>The market {status.now >= status.next_open ? "is open until" : "opens"} {status.now >= status.next_open ? "" : `${weekday(status.next_open)}, `}{ny(status.now >= status.next_open ? status.next_close : status.next_open, false)} New York, {il(status.now >= status.next_open ? status.next_close : status.next_open)} Israel{status.early_close ? ". It closes early that day" : ""}.</p>
          {status.job && <p>The engine is busy: {status.job.toLowerCase()}.</p>}
          </div>
          <Link className="btn primary" href="/test"><Icon name="play" />Replay a past day</Link>
        </section>
      )}
      <LivePerformance status={status} live={live} />
      {v && <RunView ch={live} symbols={symbols} />}
      {!status.running && <div className="cols">
        <section className="panel"><h2>Connections</h2><ul className="check-list">{OUTSIDE.map(([k, name, use]) => <li key={k}><span className="dot" style={{ marginTop: 6, borderRadius: 5, background: status.connections[k] ? "var(--good-mark)" : "var(--line-strong)" }} /><span>{name}: {status.connections[k] ? "connected" : "not set up"}. <span className="muted">Used for {use}.</span></span></li>)}</ul></section>
        <section className="panel"><h2>Limits that are always on</h2><ul className="check-list"><Limit>A loss of 1% in a day closes everything and stops trading until the next day.</Limit><Limit>At most 25% of the account in one stock, 3 open positions and 10 trades a day.</Limit><Limit>The kill switch closes everything and stays on until you release it.</Limit><Limit>Every order is checked for size, price and age before it is sent.</Limit>
          {status.live_cap && status.mode === "live" && <Limit>Positions are limited to {usd(status.live_cap.usd, 0)} each for now.</Limit>}</ul></section>
      </div>}
    </>
  );
}
const Limit = ({ children }: { children: React.ReactNode }) => <li><span className="dot" style={{ marginTop: 6, borderRadius: 5, background: "var(--ink-3)" }} /><span>{children}</span></li>;
