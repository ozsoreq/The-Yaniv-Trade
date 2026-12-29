import { count, num } from "@/lib/format";
import type { PriceHistory } from "@/lib/types";
import { Notice, Progress } from "./ui";

const left = (m: number) => (m < 90 ? count(m, "minute") : `${num(m / 60, 1)} hours`);

/** When a first test can start. The first days only teach the engine what is normal, so it needs a few. */
export function unlocks(h: PriceHistory) {
  const share = (h.first_replay - h.stored) / (h.wanted - h.stored);
  return h.minutes_left === null ? "Your first test unlocks after the first few days." : `Your first test unlocks in about ${left(Math.max(1, Math.ceil(h.minutes_left * share)))}.`;
}

/** How far the engine is with loading past prices by itself. Nothing once they are in. */
export function PriceLoading({ h }: { h: PriceHistory }) {
  if (!h.on || (!h.loading && !h.error)) return null;
  if (!h.loading) return <Notice kind="warn">{h.error}</Notice>;
  if (h.older) return <p className="small muted" role="status">Loading older days in the background, for the coach: {h.stored} are in. It goes on for up to two years of prices, or until the engine’s disk is almost full.</p>;
  const days = Math.min(h.stored, h.wanted);
  return (
    <section className="panel" role="status">
      <div className="panel-head"><h2>Loading real past prices</h2><span className="tag">{days} of {h.wanted} days</span></div>
      <Progress label="Past prices loaded" done={days / h.wanted} />
      <p className="muted">{h.stored < h.first_replay
        ? unlocks(h) : "You can already test the newest days, and older ones follow."}{h.minutes_left !== null && ` All ${h.wanted} days are in after about ${left(h.minutes_left)}.`} You can close this page; the engine carries on. It pauses while Mock or Live is trading.</p>
      {h.held_by && <p className="tiny">{h.held_by === "alpaca" ? "The speed is set by Alpaca’s free plan, which allows 200 requests a minute." : "The engine’s server is the slow part. A bigger machine in Fly would load faster."}</p>}
    </section>
  );
}
