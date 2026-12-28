"use client";

import { useMemo, useState } from "react";
import { SETUPS, duration, num, price, signed, signedPct, tone, usd } from "@/lib/format";
import type { Channel } from "@/lib/socket";
import type { LogItem, Trade } from "@/lib/types";
import { MarkerLegend, PriceChart, type Marker } from "./PriceChart";
import { Icon, Seg, Time } from "./ui";

const MARKET: Record<string, string> = { trend_up: "Trending up", trend_down: "Trending down", sideways: "Sideways", too_wild: "Too wild", unknown: "Not clear yet" };
const at = (m: LogItem) => (m.t === "trade" ? m.r.exit_ts : m.r.ts);

/** Markers for the trades of this session, from the messages of the engine. */
function useMarkers(log: LogItem[]) {
  return useMemo(() => {
    const out: Record<string, Marker[]> = {};
    const net = new Map(log.filter((m): m is { t: "trade"; r: Trade } => m.t === "trade").map((m) => [m.r.id, m.r]));
    const side = new Map(log.flatMap((m) => (m.t === "decision" && m.r.trade_id ? [[m.r.trade_id, m.r.decision.side] as const] : [])));
    for (const m of log) {
      if (m.t !== "fill") continue;
      const t = net.get(m.r.trade_id);
      const s = (t?.side ?? side.get(m.r.trade_id) ?? "long") as "long" | "short";
      const entry = m.r.leg === "entry";
      (out[m.r.symbol] ??= []).push({ ts: m.r.ts, price: m.r.price, side: s, kind: entry ? "entry" : (t?.net ?? 0) >= 0 ? "gain" : "loss",
        text: `${(entry ? s === "long" : s !== "long") ? "Bought" : "Sold"} ${m.r.qty} at ${price(m.r.price)}${!entry && t ? `, ${signed(t.net)} after costs` : ""}` });
    }
    return out;
  }, [log]);
}

export function RunView({ ch, symbols, noPrices = false }: { ch: Channel; symbols: string[]; noPrices?: boolean }) {
  const { view, px, log } = ch;
  const [chosen, choose] = useState<string | null>(null);
  const [span, setSpan] = useState("600");
  const [show, setShow] = useState<"all" | "trades" | "skipped">("all");
  const markers = useMarkers(log);
  const held = new Map(view?.positions.map((p) => [p.symbol, p]));
  const sym = chosen && symbols.includes(chosen) ? chosen : view?.positions[0]?.symbol ?? symbols[0];
  const pos = held.get(sym);
  const tile = view?.stocks[sym];
  const levels = pos ? [...(pos.entry ? [{ price: pos.entry, label: "Entry" }] : []), ...(pos.stop ? [{ price: pos.stop, label: "Stop" }] : []), ...(pos.target ? [{ price: pos.target, label: "Target" }] : [])] : [];
  const items = log.filter((m) => m.t !== "fill" && (show === "all" ? !(m.t === "decision" && m.r.decision.action === "SKIP") : show === "skipped" ? m.t === "decision" && m.r.decision.action === "SKIP" : m.t === "trade" || (m.t === "decision" && m.r.decision.action !== "SKIP")));
  return (
    <>
      <div className="tiles">{symbols.map((s) => {
        const t = view?.stocks[s];
        const p = held.get(s);
        return (
          <button key={s} className={`tile ${p ? "holding" : ""}`} aria-pressed={s === sym} onClick={() => choose(s)}>
            <header><b>{s}</b><span className="nowrap">{t?.p ? price(t.p) : "–"} {t?.chg !== undefined && <span className={`small ${tone(t.chg)}`}>{signedPct(t.chg)}</span>}</span></header>
            <PriceChart series={px[s]} markers={markers[s]} height={54} span={600} small label={`${s}, last ten minutes`} />
            <span className="why">{p ? <>Holding {p.qty}, <span className={tone(p.pnl)}>{signed(p.pnl)}</span></> : t?.why ? t.why[0].toUpperCase() + t.why.slice(1) : ""}</span>
          </button>
        );
      })}</div>
      <div className="cols wide-left">
        <div className="stack" style={{ gap: 20 }}>
          <section className="panel">
            <div className="panel-head"><h2>{sym} {tile?.p && <span className="muted" style={{ fontWeight: 400 }}>{price(tile.p)}</span>}</h2>
              <Seg label="Time shown" value={span} onChange={setSpan} options={[["120", "2 min"], ["600", "10 min"], ["1800", "30 min"]]} /></div>
            {noPrices ? <div className="empty"><p>Prices are not drawn at maximum speed. Choose 60× or slower to watch the graph.</p></div>
              : <><PriceChart series={px[sym]} markers={markers[sym]} levels={levels} span={Number(span)} label={`${sym} price, one point per second`} /><MarkerLegend /></>}
            {tile?.flow !== undefined && <dl className="stats">
              <Small k="Order flow" v={`${num(tile.flow, 1)}× normal`} /><Small k="Volume" v={`${num(tile.rvol ?? 0, 1)}× normal`} /><Small k="Spread" v={`${num(tile.spread ?? 0, 1)} bps`} />
              <Small k="2-minute volatility" v={`${num(tile.vol ?? 0, 1)} bps`} /><Small k="From average price" v={`${num(tile.vwap ?? 0, 0)} bps`} /></dl>}
          </section>
          <section className="panel">
            <h2>Open positions</h2>
            {view?.positions.length ? <div className="scroll"><table>
              <thead><tr><th>Stock</th><th className="n">Shares</th><th className="n">In</th><th className="n">Stop</th><th className="n">Target</th><th className="n">Held</th><th className="n">After costs</th><th>Reason</th></tr></thead>
              <tbody>{view.positions.map((p) => <tr key={p.id}><td><button className="link" onClick={() => choose(p.symbol)}>{p.symbol}</button>{p.side === "short" && " short"}<br /><span className="tiny">{SETUPS[p.setup] ?? p.setup}</span></td>
                <td className="n">{p.qty < p.ordered ? `${p.qty} of ${p.ordered}` : p.qty}</td><td className="n">{p.entry ? price(p.entry) : "–"}</td><td className="n">{p.stop ? price(p.stop) : "None"}</td><td className="n">{p.target ? price(p.target) : "None"}</td>
                <td className="n">{p.since ? duration(Math.max(0, view.ts - p.since)) : "–"}</td><td className={`n strong ${tone(p.pnl)}`}>{signed(p.pnl)}</td><td className="wide small">{p.closing ? "Closing now. " : ""}{p.reason}</td></tr>)}</tbody>
            </table></div> : <p className="muted">None right now.</p>}
          </section>
        </div>
        <section className="panel">
          <dl className="stats">
            <Small k="Account" v={view ? usd(view.equity, 0) : "–"} /><Small k="Trades" v={view ? `${view.trades_today} of 10` : "–"} /><Small k="Market" v={view ? MARKET[view.market] ?? view.market : "–"} />
          </dl>
          <div className="panel-head"><h2>What happened</h2><Seg label="Show" value={show} onChange={setShow} options={[["all", "All"], ["trades", "Trades"], ["skipped", "Skipped"]]} /></div>
          {items.length ? <ol className="log">{items.slice(-150).reverse().map((m, i) => <li key={items.length - i}><Time ts={at(m)} /><LogText m={m} /></li>)}</ol> : <p className="muted">Nothing yet.</p>}
        </section>
      </div>
    </>
  );
}

function LogText({ m }: { m: LogItem }) {
  switch (m.t) {
    case "trade": return <span><b>{m.r.symbol}</b> <span className={tone(m.r.net)}>{signed(m.r.net)}</span>. {m.r.exit_text}</span>;
    case "decision": return m.r.decision.action === "SKIP"
      ? <span><b>{m.r.symbol}</b> {(SETUPS[m.r.decision.setup] ?? m.r.decision.setup).toLowerCase()} skipped: {m.r.decision.why}</span>
      : <span>{m.r.decision.why}</span>;
    case "drill": return <span className="row" style={{ alignItems: "flex-start", flexWrap: "nowrap" }}><Icon name={m.r.passed ? "ok" : "no"} color={m.r.passed ? "var(--good-mark)" : "var(--bad-mark)"} /><span><b>{m.r.label}: {m.r.passed ? "passed" : m.r.ran ? "failed" : "did not run"}.</b> {m.r.text}</span></span>;
    case "note": return <span className={m.r.alert ? "strong" : ""}>{m.r.text}</span>;
    default: return null;
  }
}
const Small = ({ k, v }: { k: string; v: string }) => <div className="stat"><dt>{k}</dt><dd style={{ fontSize: 14 }}>{v}</dd></div>;
