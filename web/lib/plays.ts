import type { Trade } from "./types";

/** The two strategies of Mock. Night buys at the close and sells at the next open. Day follows strong moves and ends every day with nothing. */
export type Play = "night" | "day";
export type Part = Play | "both";
export type Group = { key: string; trades: number; wins: number; net: number; cost: number };
export type PlayStats = {
  start_money: number; end_money: number; days: number; good_days: number; count: number; won: number; lost: number; /** Percent a year. Only from 200 trading days on. */ year_pct: number | null;
  net: number; gross: number; cost: number; win_rate: number | null; factor: number | null; avg_win: number | null; avg_loss: number | null; streak: number;
  best: { symbol: string; net: number } | null; worst: { symbol: string; net: number } | null; drop: number; drop_pct: number; years: Record<string, number>;
  by: Record<"stock" | "side" | "exit" | "strategy", Group[]>;
};
export type Worth = { date: string; /** All of the money. */ both: number; /** The money it began with and the profits of this strategy alone. */ night: number; day: number; /** What the same money would be in a fund of the 500 largest US companies. */ fund?: number };
export type PlayResults = { curve: Worth[]; fund: { net_pct: number; year_pct: number | null; drop_pct: number } | null; trades: Trade[] } & Record<Part, PlayStats>;

export type LearningView = { running: boolean; step?: string; done?: number; total?: number; minutes_left?: number; error: string | null; waits_for: { keys?: boolean; off?: boolean; close?: boolean; next?: boolean; /** A test of the five-minute trades runs. */ test?: boolean } | null };
type Past = { from: string; to: string; days: number; year_pct: number; worst_fall_pct: number; won_pct: number; worst_day_pct: number; by_year: Record<string, number> };
export type Lab = {
  since: string | null; changed: string; tried: number; notes: { day: string; words: string; gain_bps: number; t: number; needed: number; whole: boolean; good: boolean }[];
  changes: { day: string; what: "new" | "back" | "dropped"; words: string; days: number; gain_bps: number }[]; watched: { words: string; since: string; role: "new" | "before"; days: number; gain_bps: number | null }[];
};
export type LearningReport = { newest: string; stocks_seen: number; model: { learned_to: string; stocks: number }; night: Past & { lab: Lab }; day: Past & { lab: Lab; chosen?: string[] }; fund: Past };
export type Plays = {
  on: boolean; ready: boolean; error: string | null; delay_s: number; five_minutes: boolean; learning: LearningView; report: LearningReport | null;
  /** What both share. `night` and `day` say how much of it each has in the market now. An older engine does not send it. */
  pot?: { money: number; began: number; since: string | null; night: number; day: number };
  night: { made: number; since: string | null; holding: { day: string; ts: number; share: number; weak?: boolean; wild?: boolean; stocks: { symbol: string; qty: number; price: number; rank: number }[] } | null; picked: { day: string; ranked: number; share: number; weak?: boolean; wild?: boolean; best: { symbol: string }[] } | null };
  day: {
    made: number; since: string | null; open: { symbol: string; side: "long" | "short"; qty: number; entry_ts: number; entry_price: number; price: number; pnl: number }[];
    seen: Record<string, { price: number; up: number | null; down: number | null; open: number | null }>; markets: string[]; over: boolean; today: string | null;
  };
};
export type PlayTestOptions = { from: string | null; to: string | null; money: number; learning: LearningView };

export const PART: Record<Part, string> = { both: "Both", night: "Night", day: "Day" };
/** What a part is worth on one day, and what the index fund would be worth with the same money. */
export const worthOf = (r: PlayResults, part: Part) => r.curve.map((c) => ({ date: c.date, worth: c[part] ?? c.night + c.day, fund: c.fund }));
