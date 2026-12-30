import { ny, nyDay } from "./format";
import type { Trade } from "./types";

export type Point = { ts: number; net: number; gross: number; drop: number; trade: Trade | null };
export type Dim = "stock" | "setup" | "exit" | "hour" | "why" | "side";
export type Group = { key: string; trades: number; wins: number; net: number; cost: number };

const total = (xs: Trade[], f: (t: Trade) => number) => xs.reduce((s, t) => s + f(t), 0);

/** The performance numbers of a set of finished trades. A win is a trade that made money after its costs. */
export function analyse(trades: Trade[]) {
  const rows = [...trades].sort((a, b) => a.exit_ts - b.exit_ts);
  const won = rows.filter((t) => t.net > 0), lost = rows.filter((t) => t.net <= 0);
  const made = total(won, (t) => t.net), gone = -total(lost, (t) => t.net);
  let net = 0, gross = 0, peak = 0, streak = 0, worstStreak = 0;
  const points: Point[] = rows.map((t) => {
    net += t.net;
    gross += t.gross;
    peak = Math.max(peak, net);
    streak = t.net > 0 ? 0 : streak + 1;
    worstStreak = Math.max(worstStreak, streak);
    return { ts: t.exit_ts, net, gross, drop: net - peak, trade: t };
  });
  if (rows.length) points.unshift({ ts: rows[0].entry_ts, net: 0, gross: 0, drop: 0, trade: null });
  const byNet = [...rows].sort((a, b) => a.net - b.net);
  const days = new Map<string, { day: string; net: number; trades: number; cost: number }>();
  for (const t of rows) {
    const day = nyDay(t.exit_ts), d = days.get(day) ?? { day, net: 0, trades: 0, cost: 0 };
    days.set(day, { day, net: d.net + t.net, trades: d.trades + 1, cost: d.cost + t.cost });
  }
  return {
    count: rows.length, net, gross, cost: total(rows, (t) => t.cost), points, days: [...days.values()],
    won: won.length, lost: lost.length, winRate: rows.length ? won.length / rows.length : null,
    avgWin: won.length ? made / won.length : null, avgLoss: lost.length ? -gone / lost.length : null,
    factor: gone > 0 ? made / gone : null, perTrade: rows.length ? net / rows.length : null,
    drop: Math.max(0, ...points.map((p) => -p.drop)), best: byNet.at(-1) ?? null, worst: byNet[0] ?? null,
    held: rows.length ? Math.round(total(rows, (t) => t.exit_ts - t.entry_ts) / rows.length) : null, worstStreak,
  };
}
export type Analysis = ReturnType<typeof analyse>;

const KEY: Record<Dim, (t: Trade) => string> = {
  why: (t) => (t.pace ? "filler trade" : "good signal"), stock: (t) => t.symbol, setup: (t) => t.setup, exit: (t) => t.exit_reason, side: (t) => t.side, hour: (t) => `${ny(t.entry_ts, false).slice(0, 2)}:00`,
};

export function groupBy(trades: Trade[], dim: Dim): Group[] {
  const m = new Map<string, Group>();
  for (const t of trades) {
    const key = KEY[dim](t), g = m.get(key) ?? { key, trades: 0, wins: 0, net: 0, cost: 0 };
    m.set(key, { key, trades: g.trades + 1, wins: g.wins + (t.net > 0 ? 1 : 0), net: g.net + t.net, cost: g.cost + t.cost });
  }
  return [...m.values()].sort((a, b) => (dim === "hour" ? a.key.localeCompare(b.key) : b.net - a.net));
}
