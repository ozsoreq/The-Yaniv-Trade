const NY = "America/New_York";
const IL = "Asia/Jerusalem";
const cache = new Map<string, Intl.DateTimeFormat>();

function fmt(zone: string, o: Intl.DateTimeFormatOptions) {
  const k = zone + JSON.stringify(o);
  let f = cache.get(k);
  if (!f) cache.set(k, (f = new Intl.DateTimeFormat("en-US", { timeZone: zone, hourCycle: "h23", ...o })));
  return f;
}

const HM: Intl.DateTimeFormatOptions = { hour: "2-digit", minute: "2-digit" };
const HMS: Intl.DateTimeFormatOptions = { ...HM, second: "2-digit" };
export const ny = (ts: number, seconds = true) => fmt(NY, seconds ? HMS : HM).format(ts * 1000);
export const il = (ts: number) => fmt(IL, HM).format(ts * 1000);
export const nyDay = (ts: number) => new Intl.DateTimeFormat("en-CA", { timeZone: NY }).format(ts * 1000);
export const weekday = (ts: number) => fmt(NY, { weekday: "short", day: "numeric", month: "short" }).format(ts * 1000);
/** A New York hour in Israel on these days: "17:00", or "16:00 or 17:00" when the clocks changed in between. */
export const hourInIsrael = (days: string[], hour: string) => {
  const gaps = new Set(days.map((d) => {
    const at = Date.parse(`${d}T17:00:00Z`) / 1000;
    return (Number(il(at).slice(0, 2)) - Number(ny(at, false).slice(0, 2)) + 24) % 24;
  }));
  return [...gaps].sort().map((g) => `${String((Number(hour.slice(0, 2)) + g) % 24).padStart(2, "0")}:00`).join(" or ");
};

/** A calendar date such as 2026-12-15, which has no time zone. */
export const day = (d: string, year = true) =>
  new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short", ...(year ? { year: "numeric" } : {}) }).format(new Date(`${d.slice(0, 10)}T00:00:00Z`));

const utc = (d: string, o: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", ...o }).format(new Date(`${d.slice(0, 10)}T00:00:00Z`));
/** "15 Dec", for chart axes and table cells. */
export const dayMonth = (d: string) => utc(d, { day: "numeric", month: "short" });
/** "December 2026" */
export const monthYear = (d: string) => utc(`${d.slice(0, 7)}-01`, { month: "long", year: "numeric" });
/** "15 Dec 2026", or "15 to 23 Dec 2026" without repeating the month or the year. */
export function dayRange(a: string, b: string) {
  const end = utc(b, { day: "numeric", month: "short", year: "numeric" });
  if (a === b) return end;
  const start = a.slice(0, 7) === b.slice(0, 7) ? String(Number(a.slice(8, 10))) : a.slice(0, 4) === b.slice(0, 4) ? dayMonth(a) : utc(a, { day: "numeric", month: "short", year: "numeric" });
  return `${start} to ${end}`;
}
/** The name of a test, in words. */
export const testName = (kind: string, days: string[], label: string) =>
  !days.length ? label : `${kind === "compare" ? "Comparison on" : kind === "follow" ? "Live prices of" : "Replay of"} ${dayRange(days[0], days[days.length - 1])}`;

const minus = (s: string) => s.replace("-", "−");
export const usd = (v: number, digits = 2) => minus(v.toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: digits, maximumFractionDigits: digits }));
export const signed = (v: number, digits = 2) => {
  const r = Number(v.toFixed(digits));
  return (r > 0 ? "+" : "") + usd(r === 0 ? 0 : r, digits);
};
/** Without cents once they no longer matter. */
export const cents = (v: number) => (Math.abs(v) >= 100_000 ? 0 : 2);
/** For the axis of a chart: "$1.5M" from a million on. */
export const axisUsd = (v: number, step: number) => (Math.abs(v) >= 1e6 ? `${minus(usd(v / 1e6, step < 1e5 ? 2 : step < 1e6 ? 1 : 0))}M` : usd(v, step < 1 ? 2 : 0));
export const pct = (v: number, digits = 1) => minus(`${v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}%`);
export const signedPct = (v: number, digits = 2) => (v > 0 ? "+" : "") + pct(v, digits);
export const num = (v: number, digits = 0) => minus(v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }));
export const price = (v: number) => num(v, 2);
export const count = (n: number, one: string, many = `${one}s`) => `${num(n)} ${n === 1 ? one : many}`;
export const duration = (s: number) => (s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`);
export const tone = (v: number) => (v > 0.004 ? "up" : v < -0.004 ? "down" : "");
export const SETUPS: Record<string, string> = { breakout: "Breakout", pullback: "Pullback", snapback: "Snap-back", practice: "Practice", recovered: "Recovered", night: "Night", day: "Day" };
export const COSTS: Record<string, string> = { spread: "Spread", slippage: "Slippage", commission: "Commission", clearing: "Clearing", regulatory: "Regulatory fees" };
/** The engine calls pretend money on live prices "paper". On screen it is Mock. */
export const modeName = (mode: string | undefined) => (mode === "live" ? "live" : "mock");
export const isMadeUp = (source?: string) => source === "synthetic";
