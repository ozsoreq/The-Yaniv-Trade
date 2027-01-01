import type { Trade } from "./types";

/** The two strategies of Mock. Night buys at the close and sells at the next open. Day follows strong moves and ends every day with nothing. */
export type Play = "night" | "day";
export type Part = Play | "charts" | "both";
/** Who decides: the model with both strategies, or the chart reader. Each has pretend money of its own, and both trade every day. */
export type Brain = "model" | "charts";
export type Group = { key: string; trades: number; wins: number; net: number; cost: number };
export type PlayStats = {
  start_money: number; end_money: number; days: number; good_days: number; count: number; won: number; lost: number; /** Percent a year. Only from 200 trading days on. */ year_pct: number | null;
  net: number; gross: number; cost: number; win_rate: number | null; factor: number | null; avg_win: number | null; avg_loss: number | null; streak: number;
  best: { symbol: string; net: number } | null; worst: { symbol: string; net: number } | null; drop: number; drop_pct: number; years: Record<string, number>;
  by: Record<"stock" | "side" | "exit" | "strategy", Group[]> & { /** What the chart reader saw. */ reason?: Group[] };
};
export type Worth = { date: string; /** All of the money. */ both: number; /** The money it began with and the profits of this strategy alone. */ night?: number; day?: number; charts?: number; /** What the same money would be in a fund of the 500 largest US companies. */ fund?: number };
export type PlayResults = { curve: Worth[]; fund: { net_pct: number; year_pct: number | null; drop_pct: number } | null; trades: Trade[]; both: PlayStats; /** Each part alone: the nights, and the days of the model or of the chart reader. An older engine has no nights for the chart reader. */ night?: PlayStats; day?: PlayStats; charts?: PlayStats };

export type LearningView = { running: boolean; step?: string; done?: number; total?: number; minutes_left?: number; error: string | null; waits_for: { keys?: boolean; off?: boolean; close?: boolean; next?: boolean; /** A test of the five-minute trades runs. */ test?: boolean } | null };
type Past = { from: string; to: string; days: number; year_pct: number; worst_fall_pct: number; won_pct: number; worst_day_pct: number; by_year: Record<string, number> };
export type Lab = {
  since: string | null; changed: string; tried: number; notes: { day: string; words: string; gain_bps: number; t: number; needed: number; whole: boolean; good: boolean }[];
  changes: { day: string; what: "new" | "back" | "dropped"; words: string; days: number; gain_bps: number }[]; watched: { words: string; since: string; role: "new" | "before"; days: number; gain_bps: number | null }[];
};
/** In percent: what a market usually moves in a day, the rise after which chart reading buys it, the fall at which that loss is cut, the rise that the day strategy needs at noon, and how many times the usual move that is. */
export type OwnNumbers = { usual: number | null; needs: number | null; stop: number | null; rise: number | null; times: number };
export type OwnRow = { market: string; /** Of one order, in hundredths of a percent. */ cost: number; /** Whether chart reading trades it, and whether the day strategy does. */ charts: boolean; day: boolean; now: OwnNumbers; before: OwnNumbers };
/** Ideas that are written down every day without money, in percent, beside what the night strategy made on the same nights. */
export type WatchReport = { began: string; nights: number; made: number; /** Three goals choose together. */ vote: number; /** Evenings on which it would have stayed out, and what that would have left. */ weak: number; cash: number; /** Bets against big risers. */ days: number; fades: number; fade_each: number | null };
export type LearningReport = { /** An older engine does not send these two. */ own?: OwnRow[]; watch?: WatchReport; newest: string; stocks_seen: number; model: { learned_to: string; stocks: number }; night: Past & { lab: Lab }; day: Past & { lab: Lab; chosen?: string[] }; fund: Past };
export type Plays = {
  /** Which is shown and counted in the top bar. An older engine only has the model, and does not send it. */ brain?: Brain | "rush" | "many"; /** By what the charts are read. An older engine says "balance" or nothing. */ by?: "lean" | "balance";
  on: boolean; ready: boolean; error: string | null; delay_s: number; five_minutes: boolean; learning: LearningView; report: LearningReport | null;
  /** What both share. `night` and `day` say how much of it each has in the market now. An older engine does not send it. */
  pot?: { money: number; began: number; since: string | null; night: number; day: number };
  night: { made: number; since: string | null; holding: { day: string; ts: number; share: number; weak?: boolean; wild?: boolean; stocks: { symbol: string; qty: number; price: number; rank: number }[] } | null; picked: { day: string; ranked: number; share: number; weak?: boolean; wild?: boolean; best: { symbol: string; /** What its own weights like most about it. */ own?: string | null }[] } | null };
  day: {
    made: number; since: string | null; open: { symbol: string; side: "long" | "short"; qty: number; entry_ts: number; entry_price: number; price: number; pnl: number }[];
    seen: Record<string, { price: number; up: number | null; open: number | null }>; markets: string[]; over: boolean; today: string | null;
  };
};
export type PlayTestOptions = { from: string | null; to: string | null; money: number; learning: LearningView; /** Only of the chart reader. */ by?: Plays["by"] };

/** The chart reader right now. */
export type ChartsNow = {
  on: boolean; error: string | null; delay_s: number; money: number; began: number; since: string | null; /** What it holds at night, and what that cost. An older engine does not have it. */ night?: Plays["night"]; overnight?: number; /** The day whose prices are here. */ today: string | null; over: boolean; minutes: number;
  /** How far the market leans away from its balance, from -1, down, to 1, up. An older engine does not send it. */ lean?: number | null; /** How far it must lean for a trade, and below what the trade is closed. */ needs: number; leaves: number; places: number;
  /** × the usual move of a market in a day: the rise it needs before it is bought, and the fall at which the loss is cut. An older engine does not send `wrong`. */ lead: number; wrong?: number; /** What it buys, and how many trades of today are over. */ trades: string[]; finished: number;
  open: { symbol: string; side: "long" | "short"; qty: number; entry_ts: number; entry_price: number; reason: string; price: number; pnl: number; stop: number }[];
  charts: { market: string; price: number; balance: number; points: -1 | 0 | 1; /** What it usually moves in a day, in percent. */ usual_pct?: number; change_pct: number | null }[]; markets: string[];
  speed: { usual_ms: number; slowest_ms: number; decisions: number; asked_ms: number | null } | null;
};
export type ChartOf = {
  market: string; day: string; open_ts: number; /** Of every minute since the open. */ price: number[]; high: number[]; low: number[]; balance: number[]; yesterday: number | null; open?: number; /** Above this it has risen enough to be bought. */ enough?: number | null; trades: { side: 1 | -1; enter: number; entry: number; leave: number | null; exit: number | null; stop: number; why: string }[];
};

export const PART: Record<string, string> = { both: "Both", night: "Night", day: "Day", charts: "Chart reading" };
/** An older engine has three styles of chart reading. */
export const brainOf = (p: Plays | null | undefined): Brain => (!p?.brain || p.brain === "model" ? "model" : "charts");
export const WHO: ["model" | "charts", string][] = [["model", "Model"], ["charts", "Chart reading"]];
export const nameOfBrain = (b: Brain, nights = false) => (b === "model" ? "Model, day and night" : `Chart reading${nights ? ", day and night" : ""}`);
export const resultsOf = (b: Brain) => (b === "model" ? "/plays/results?" : "/charts/results?");
export const testOf = (b: Brain) => (b === "model" ? "/plays/test?" : "/charts/test?");
export type Other = { name: string; s: PlayStats };
/** The parts of a result: the nights, and what works by day. */
export const partsOf = (r: PlayResults | null, b: Brain): Part[] => { const byDay: Part = b === "model" ? "day" : b; return r?.night && r[byDay] ? ["night", byDay] : []; };
export const nameOfPart = (p: Part) => (p === "both" ? "Day and night together" : p === "night" ? "Night strategy" : p === "day" ? "Day strategy" : "Chart reading by day");
/** What a part is worth on one day, and what the index fund would be worth with the same money. */
export const worthOf = (r: PlayResults, part: Part) => r.curve.map((c) => ({ date: c.date, worth: c[part] ?? c.both, fund: c.fund }));

/** What Mock saved, day by day. */
/** “rush” and “many” are two older styles of chart reading, whose days stay on record. */
export type Pot = Brain | "rush" | "many" | "older";
export type DaySum = { trades: number; won: number; bought: number; gross: number; cost: number; net: number };
export type DayRecord = { date: string; pot: Pot; night: DaySum | null; day: DaySum | null; all: DaySum; /** All purchases added up, with what is still held. An older engine does not send it, and not the next one. */ invested?: number; /** All purchases and all sales added up. */ traded?: number; /** The Nasdaq on that day, in percent. */ nasdaq?: number | null; balance: number | null; /** Whether the day is finished. */ over: boolean; /** Not sold yet. */ held: number; /** Not if it was before the money was set again. */ counts: boolean };
export type Records = { pots: { key: Pot; name: string }[]; days: DayRecord[] };
type Held = { part: "night" | "day"; symbol: string; side: "long" | "short"; qty: number; entry_ts: number; entry_price: number; reason: string };
export type DayDetails = { trades: (Held & { id: string; exit_ts: number; exit_price: number; gross: number; costs: Record<string, number>; cost: number; net: number; exit_text: string })[]; held: Held[]; said: { ts: number; text: string }[] };
