export type Mode = "paper" | "live";
export type Tile = { p?: number; bid?: number; ask?: number; v?: number; chg?: number; why: string; flow?: number; spread?: number; vol?: number; vwap?: number; rvol?: number };
export type Position = { id: string; symbol: string; side: "long" | "short"; setup: string; qty: number; ordered: number; entry: number; stop: number | null; target: number | null; since: number; pnl: number; reason: string; closing: boolean };
export type View = {
  ts: number; mode: string; market: string; pnl: number; equity: number; trades_today: number; /** Engines from before December 29 do not send it. */ trades_limit?: number; /** The least trades a day that it aims for. 0 without such a goal. */ trades_goal?: number; halted: string | null; killed: boolean;
  feed_silent_s: number; db_ok: boolean; stocks: Record<string, Tile>; positions: Position[]; crashed?: boolean;
};
export type Costs = { spread: number; slippage: number; commission: number; clearing: number; regulatory: number };
export type Trade = {
  id: string; symbol: string; side: "long" | "short"; setup: string; qty: number; entry_ts: number; exit_ts: number; entry_price: number; exit_price: number;
  exit_reason: string; reason: string; exit_text: string; gross: number; costs: Costs; cost: number; net: number; expected_bps: number; cost_bps: number;
  signals: Record<string, number>; settings_version: number; stop: number; target: number | null;
  /** Only made to reach the day's number of trades. Older trades do not have it. */ pace?: boolean;
};
export type Decision = { symbol: string; ts: number; trade_id: string | null; signals: Record<string, number>; decision: { setup: string; side: string; action: "BUY" | "SHORT" | "SKIP"; why: string; signal: string; shares: number; expected_move_bps: number; cost_bps: number } };
export type FillMsg = { trade_id: string; symbol: string; ts: number; leg: string; qty: number; price: number };
export type Note = { ts: number; kind: string; text: string; alert: boolean };
export type DrillResult = { ts: number; key: string; label: string; passed: boolean; ran: boolean; text: string; seconds: number };
export type LogItem =
  | { t: "trade"; r: Trade } | { t: "decision"; r: Decision } | { t: "note"; r: Note } | { t: "fill"; r: FillMsg } | { t: "drill"; r: DrillResult };

export type Param = { key: string; label: string; kind: "number" | "time"; default: number | string; unit: string; min: number | null; max: number | null; step: number | null };
export type Capability = { key: string; group: string; label: string; default_on: boolean; what: string; warning: string; params: Param[] };
export type CapValue = { enabled?: boolean } & Record<string, unknown>;
export type SettingsDoc = { all: Record<string, CapValue>; stocks: Record<string, Record<string, CapValue>> };
export type Capabilities = { version: number; doc: SettingsDoc; meta: Capability[]; symbols: string[]; locked: boolean; mode: Mode; versions: { version: number; note: string; created_at: string }[] };
export type Change = { capability: string; stock: string | null; setting: string; from: string; to: string };

export type Summary = { days: number; trades: number; net: number; gross: number; cost: number; win_rate: number | null; largest_drop: number; largest_drop_pct: number; start_money: number; end_money: number };
export type RunPart = { label?: string; summary: Summary; trades: Trade[]; practice_trades: number; skipped: { why: string; count: number }[]; days: { day: string; net: number; trades: number; halted: string | null }[] };
export type Run = {
  id: string; kind: "replay" | "follow" | "compare"; status: string; label: string; source: string; running: boolean; created_at: string;
  config: { days: string[]; symbols: string[]; start_money: number; stress: number; speed: number; settings: SettingsDoc; risk_mode?: "low" | "high" | null; variants: { label: string; settings: SettingsDoc }[]; seen_in_tuning: boolean; weights_kind: string; weights_version: number };
  differences: Change[];
  result: (Partial<RunPart> & { variants?: RunPart[]; drills?: DrillResult[]; error?: string }) | null;
};
export type RunRow = { risk_mode?: "low" | "high" | null; id: string; kind: string; status: string; label: string; source: string; created_at: string; days: string[]; error: string | null; summary: Summary | null; variants: { label: string; summary: Summary }[] };
export type DrillInfo = { key: string; label: string; expects: string };
/** Past prices that the engine loads by itself. An engine from before this existed does not send it. */
export type PriceHistory = { on: boolean; loading: boolean; error: string | null; stored: number; wanted: number; first_replay: number; minutes_left: number | null; held_by?: "alpaca" | "server" | null; older?: boolean; older_wanted?: number };
export type TestOptions = { history?: PriceHistory; days: string[]; sources: Record<string, string>; drills: DrillInfo[]; live_prices: boolean; drill_state: Record<string, { passed: boolean; text: string }> };

export type Slice = { key: string; trades: number; net: number; cost: number; win_rate: number };
export type Breakdown = { stock: Slice[]; setup: Slice[]; hour: Slice[] };
export type Day = { day: string; net: number; cost: number; trades: number; wins: number; largest_drop: number; start_equity: number; end_equity: number; settings_version: number };
export type Results = { days: Day[]; trades: Trade[]; count: number; net: number; gross: number; cost: number; costs: Partial<Costs>; win_rate: number | null; largest_drop: number; by: Breakdown; by_version: { version: number; trades: number; net: number; per_trade: number }[]; running_monthly: number };

export type Status = {
  mode: Mode; /** How late the prices are, in seconds. 0 with a broker. */ delay_s?: number; running: boolean; why_not: string | null; job: string | null; next_open: number; next_close: number; early_close: boolean; now: number; killed: boolean;
  trial: { active?: boolean; start?: string } | null; feed: { connected: boolean; delayed: boolean; error: string | null }; connections: Record<string, boolean>;
  db_ok: boolean; coach_waiting?: boolean; records_waiting: number; speed: { slowest_ms: number; behind_s: number }; weights: { version: number; kind: string } | null; live_cap: { usd: number; since: string } | null;
  /** Whether the five-minute trades run. Engines from before December 30 always run them, and do not say so. */ five_minutes?: boolean; /** What the day and night strategies made today, after costs. */ plays_today?: number | null;
  trades_limit?: number; stop_loss_off: string[]; not_as_tested: string[]; today: Day | null; version: string;
};
export type Report = { id: number; symbol: string; day: string; end_day: string | null; time: string | null; confirmed: boolean; eps_expected: number | null; eps_actual: number | null; reaction_pct: number | null; source: string };
export type CalEvent = { id: number; kind: string; symbol: string | null; day: string; end_day: string | null; time: string | null; title: string; confirmed: boolean; source: string };
export type StockRow = { symbol: string; name: string; group: string; active: boolean; how: string; next_report: Report | null };
export type Fees = {
  applies_from: string; active_broker: string; tax_pct: number; slippage_per_share: number; hosting: Record<string, number>; regulatory: Record<string, number>;
  brokers: Record<string, { label: string; note?: string } & Record<string, number | string>>;
};
export type Expenses = {
  days: number; trades: number; short_run: boolean; gross: number; cost: number; net: number;
  by_type: { type: string; amount: number; share: number; label: "known" | "estimated" }[];
  where: Record<"stock" | "setup" | "hour", { key: string; trades: number; per_trade: number }[]>;
  monthly: { trading: number; server: number; data: number; storage: number; database: number; total: number; break_even_pct: number; net_after_running: number };
  tax: { pct: number; amount: number };
  brokers: { key: string; label: string; note: string; known_fees: number; per_trade: number; data_monthly: number; monthly_total: number; break_even_pct: number }[];
  test_itself: { server_hours: number; server_cost: number; storage_gb: number; storage_cost: number }; fees_from: string;
};
