"use client";

import { useMemo, useState } from "react";
import { COSTS, SETUPS, count, dayMonth, duration, il, ny, nyDay, num, price, signed, tone, usd } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { Series } from "@/lib/socket";
import type { Trade } from "@/lib/types";
import { PriceChart, MarkerLegend, type Marker } from "./PriceChart";
import { Dialog } from "./ui";

export function tradeMarkers(t: Trade): Marker[] {
  return [
    { ts: t.entry_ts, price: t.entry_price, kind: "entry", side: t.side, text: `${t.side === "long" ? "Bought" : "Sold short"} ${t.qty} at ${price(t.entry_price)}` },
    { ts: t.exit_ts, price: t.exit_price, kind: t.net >= 0 ? "gain" : "loss", side: t.side, text: `Closed at ${price(t.exit_price)}: ${signed(t.net)}` },
  ];
}

export function TradeTable({ trades, dates = false }: { trades: Trade[]; dates?: boolean }) {
  const [open, setOpen] = useState<Trade | null>(null);
  const [all, setAll] = useState(false);
  const rows = useMemo(() => [...trades].sort((a, b) => b.exit_ts - a.exit_ts), [trades]);
  if (!rows.length) return <div className="empty">No trades.</div>;
  return (
    <>
      <div className="scroll"><table className="fold three">
        <thead><tr><th>Opened</th><th>Stock</th><th>Setup</th><th className="n">Shares</th><th className="n">In</th><th className="n">Out</th><th className="n">Held</th><th className="n">Costs</th><th className="n">After costs</th><th>Why</th></tr></thead>
        <tbody>{(all ? rows : rows.slice(0, 50)).map((t) => (
          <tr key={t.id} className="click" onClick={() => setOpen(t)}>
            <td className="nowrap"><button className="link" title={`${il(t.entry_ts)} Israel`}>{dates && `${dayMonth(nyDay(t.entry_ts))}, `}{ny(t.entry_ts)}</button></td>
            <td className="strong" data-k="Stock">{t.symbol}</td><td data-k="Setup">{SETUPS[t.setup] ?? t.setup}{t.side === "short" && ", short"}</td>
            <td className="n" data-k="Shares">{t.qty}</td><td className="n" data-k="In">{price(t.entry_price)}</td><td className="n" data-k="Out">{price(t.exit_price)}</td>
            <td className="n" data-k="Held">{duration(t.exit_ts - t.entry_ts)}</td><td className="n" data-k="Costs">{usd(t.cost)}</td><td className={`n strong corner ${tone(t.net)}`}>{signed(t.net)}</td>
            <td className="wide rest small muted" data-k="Why">{t.exit_reason[0].toUpperCase() + t.exit_reason.slice(1)}</td>
          </tr>))}</tbody>
      </table></div>
      {rows.length > 50 && !all && <button className="link" onClick={() => setAll(true)}>Show all {num(rows.length)} trades</button>}
      {open && <TradeDialog t={open} onClose={() => setOpen(null)} />}
    </>
  );
}

const SIGNALS: [string, string, string][] = [
  ["flow_10s", "Order flow, 10 seconds", "× normal"], ["buy_share_30s", "Bought at the ask, 30 seconds", "%"], ["momentum_60s_bps", "Move in 60 seconds", "bps"],
  ["vs_market_60s_bps", "Move against the market", "bps"], ["distance_from_vwap_bps", "Distance from the average price", "bps"], ["volume_vs_normal", "Volume", "× normal"], ["volatility_2min_bps", "2-minute volatility", "bps"],
];

function TradeDialog({ t, onClose }: { t: Trade; onClose: () => void }) {
  const from = t.entry_ts - 180, to = t.exit_ts + 120;
  const { data } = useData<Series>(`/prices/${t.symbol}?day=${nyDay(t.entry_ts)}&start=${from}&end=${to}`);
  const levels = [{ price: t.stop, label: "Stop at entry" }, ...(t.target ? [{ price: t.target, label: "Target" }] : [])].filter((l) => l.price > 0);
  return (
    <Dialog title={`${t.symbol}, ${SETUPS[t.setup] ?? t.setup}: ${signed(t.net)} after costs`} onClose={onClose} big>
      <p>{t.reason}</p><p>{t.exit_text}</p>
      {data && data.t.length === 0 ? <p className="muted">No stored prices for this trade.</p>
        : <><PriceChart series={data ?? undefined} markers={tradeMarkers(t)} levels={levels} height={280} span={to - from} label={`${t.symbol} price around the trade`} /><MarkerLegend /></>}
      <div className="cols">
        <div className="stack tight"><h3>Signals when it opened</h3><dl className="kv small">{SIGNALS.map(([k, label, unit]) => t.signals[k] !== undefined && <Row key={k} k={label} v={k === "buy_share_30s" ? `${num(t.signals[k] * 100)}%` : `${num(t.signals[k], unit === "bps" ? 1 : 2)} ${unit}`} />)}
          <Row k="Expected move" v={`${num(t.expected_bps, 1)} bps, against ${num(t.cost_bps, 1)} bps of cost`} /></dl></div>
        <div className="stack tight"><h3>Costs</h3><dl className="kv small">{Object.entries(COSTS).map(([k, label]) => <Row key={k} k={label} v={usd(t.costs[k as keyof Trade["costs"]], 3)} />)}<Row k="Before costs" v={signed(t.gross)} /></dl></div>
      </div>
      <p className="tiny">Opened {ny(t.entry_ts)} New York, {il(t.entry_ts)} Israel. {count(t.qty, "share")}, held {duration(t.exit_ts - t.entry_ts)}.</p>
    </Dialog>
  );
}
const Row = ({ k, v }: { k: string; v: string }) => <><dt>{k}</dt><dd>{v}</dd></>;
