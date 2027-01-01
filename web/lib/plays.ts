import type { Trade } from "./types";

/** The two strategies of Mock. Night buys at the close and sells at the next open. Day follows strong moves and ends every day with nothing. */
export type Play = "night" | "day";
export type Part = Play | Style | "both";
/** What the chart reader waits for: a clear lean of the market, strong breaks, or only a small lean, which gives the most trades. */
export type Style = "charts" | "rush" | "many";
/** Who decides: the model with both strategies, or the chart reader in one of its styles. Each has pretend money of its own, and all trade every day. */
export type Brain = "model" | Style;
export type Group = { key: string; trades: number; wins: number; net: number; cost: number };
export type PlayStats = {
  start_money: number; end_money: number; days: number; good_days: number; count: number; won: number; lost: number; /** Percent a year. Only from 200 trading days on. */ year_pct: number | null;
  net: number; gross: number; cost: number; win_rate: number | null; factor: number | null; avg_win: number | null; avg_loss: number | null; streak: number;
  best: { symbol: string; net: number } | null; worst: { symbol: string; net: number } | null; drop: number; drop_pct: number; years: Record<string, number>;
  by: Record<"stock" | "side" | "exit" | "strategy", Group[]> & { /** What the chart reader saw. */ reason?: Group[] };
};
export type Worth = { date: string; /** All of the money. */ both: number; /** The money it began with and the profits of this strategy alone. */ night?: number; day?: number; charts?: number; rush?: number; many?: number; /** What the same money would be in a fund of the 500 largest US companies. */ fund?: number };
export type PlayResults = { curve: Worth[]; fund: { net_pct: number; year_pct: number | null; drop_pct: number } | null; trades: Trade[]; both: PlayStats; /** Each part alone: the nights, and the days of the model or of a style of the chart reader. An older engine has no nights for the chart reader. */ night?: PlayStats; day?: PlayStats; charts?: PlayStats; rush?: PlayStats; many?: PlayStats };

export type LearningView = { running: boolean; step?: string; done?: number; total?: number; minutes_left?: number; error: string | null; waits_for: { keys?: boolean; off?: boolean; close?: boolean; next?: boolean; /** A test of the five-minute trades runs. */ test?: boolean } | null };
type Past = { from: string; to: string; days: number; year_pct: number; worst_fall_pct: number; won_pct: number; worst_day_pct: number; by_year: Record<string, number> };
export type Lab = {
  since: string | null; changed: string; tried: number; notes: { day: string; words: string; gain_bps: number; t: number; needed: number; whole: boolean; good: boolean }[];
  changes: { day: string; what: "new" | "back" | "dropped"; words: string; days: number; gain_bps: number }[]; watched: { words: string; since: string; role: "new" | "before"; days: number; gain_bps: number | null }[];
};
export type LearningReport = { newest: string; stocks_seen: number; model: { learned_to: string; stocks: number }; night: Past & { lab: Lab }; day: Past & { lab: Lab; chosen?: string[] }; fund: Past };
export type Plays = {
  /** Which is shown and counted in the top bar. An older engine only has the model, and does not send it. */ brain?: Brain; styles?: Style[]; /** By what the charts are read. An older engine, which closes trades after five minutes, does not send it. */ by?: "balance";
  on: boolean; ready: boolean; error: string | null; delay_s: number; five_minutes: boolean; learning: LearningView; report: LearningReport | null;
  /** What both share. `night` and `day` say how much of it each has in the market now. An older engine does not send it. */
  pot?: { money: number; began: number; since: string | null; night: number; day: number };
  night: { made: number; since: string | null; holding: { day: string; ts: number; share: number; weak?: boolean; wild?: boolean; stocks: { symbol: string; qty: number; price: number; rank: number }[] } | null; picked: { day: string; ranked: number; share: number; weak?: boolean; wild?: boolean; best: { symbol: string }[] } | null };
  day: {
    made: number; since: string | null; open: { symbol: string; side: "long" | "short"; qty: number; entry_ts: number; entry_price: number; price: number; pnl: number }[];
    seen: Record<string, { price: number; up: number | null; down: number | null; open: number | null }>; markets: string[]; over: boolean; today: string | null;
  };
};
export type PlayTestOptions = { from: string | null; to: string | null; money: number; learning: LearningView; /** Only of the chart reader. */ styles?: Style[]; by?: "balance" };

/** The chart reader right now. */
export type ChartsNow = {
  on: boolean; error: string | null; delay_s: number; money: number; began: number; since: string | null; /** What it holds at night, and what that cost. An older engine does not have it. */ night?: Plays["night"]; overnight?: number; /** The day whose prices are here. */ today: string | null; over: boolean; minutes: number;
  /** How far the market leans away from its balance, from -1, down, to 1, up. An older engine does not send it. */ lean?: number | null; /** How far it must lean for a trade, and below what the trade is closed. */ needs: number; leaves: number; places: number;
  /** × its usual range of a day, by which a price must be away from yesterday's close, × the usual volume that a break needs, the markets it trades, the most trades a day, and those of today that are over. */ lead: number; rush: number; trades: string[]; most: number; finished: number; /** Minutes after the open until its first trade. */ first: number;
  open: { symbol: string; side: "long" | "short"; qty: number; entry_ts: number; entry_price: number; reason: string; price: number; pnl: number; stop: number; level: number }[];
  charts: { market: string; price: number; balance: number; points: -1 | 0 | 1; above: number | null; below: number | null; change_pct: number | null }[]; markets: string[];
  speed: { usual_ms: number; slowest_ms: number; decisions: number; asked_ms: number | null } | null;
};
export type ChartOf = {
  market: string; day: string; open_ts: number; /** Of every minute since the open. */ price: number[]; high: number[]; low: number[]; balance: number[]; yesterday: number | null; open?: number; above: number | null; below: number | null;
  turns: { minute: number; ts: number; price: number; side: 1 | -1 }[]; trades: { side: 1 | -1; enter: number; entry: number; leave: number | null; exit: number | null; level: number; stop: number; why: string }[];
};

export const PART: Record<string, string> = { both: "Both", night: "Night", day: "Day", charts: "Chart reading", rush: "Chart reading, strong breaks", many: "Chart reading, many trades" };
export const WHO: ["model" | "charts", string][] = [["model", "Model"], ["charts", "Chart reading"]];
export const nameOfBrain = (b: Brain, nights = false) => (b === "model" ? "Model, day and night" : `${b === "charts" ? "Chart reading, clear moves" : PART[b]}${nights ? ", and night" : ""}`);
export const resultsOf = (b: Brain) => (b === "model" ? "/plays/results?" : `/charts/results?style=${b}&`);
export const testOf = (b: Brain) => (b === "model" ? "/plays/test?" : `/charts/test?style=${b}&`);
export type Other = { name: string; s: PlayStats };
/** The parts of a result: the nights, and what works by day. */
export const partsOf = (r: PlayResults | null, b: Brain): Part[] => { const byDay: Part = b === "model" ? "day" : b; return r?.night && r[byDay] ? ["night", byDay] : []; };
export const nameOfPart = (p: Part) => (p === "both" ? "Day and night together" : p === "night" ? "Night strategy" : p === "day" ? "Day strategy" : "Chart reading by day");
/** What a part is worth on one day, and what the index fund would be worth with the same money. */
export const worthOf = (r: PlayResults, part: Part) => r.curve.map((c) => ({ date: c.date, worth: c[part] ?? c.both, fund: c.fund }));

/** What Mock saved, day by day. */
export type Pot = Brain | "older";
export type DaySum = { trades: number; won: number; bought: number; gross: number; cost: number; net: number };
export type DayRecord = { date: string; pot: Pot; night: DaySum | null; day: DaySum | null; all: DaySum; /** All purchases added up, with what is still held. An older engine does not send it, and not the next one. */ invested?: number; /** The Nasdaq on that day, in percent. */ nasdaq?: number | null; balance: number | null; /** Whether the day is finished. */ over: boolean; /** Not sold yet. */ held: number; /** Not if it was before the money was set again. */ counts: boolean };
export type Records = { pots: { key: Pot; name: string }[]; days: DayRecord[] };
type Held = { part: "night" | "day"; symbol: string; side: "long" | "short"; qty: number; entry_ts: number; entry_price: number; reason: string };
export type DayDetails = { trades: (Held & { id: string; exit_ts: number; exit_price: number; gross: number; costs: Record<string, number>; cost: number; net: number; exit_text: string })[]; held: Held[]; said: { ts: number; text: string }[] };
