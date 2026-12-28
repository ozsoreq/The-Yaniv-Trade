import { count, num } from "@/lib/format";
import type { PriceHistory } from "@/lib/types";
import { Notice, Progress } from "./ui";

const left = (m: number) => (m < 90 ? count(m, "minute") : `${num(m / 60, 1)} hours`);

/** How far the engine is with loading past prices by itself. Nothing once they are in. */
export function PriceLoading({ h }: { h: PriceHistory }) {
  if (!h.on || (!h.loading && !h.error)) return null;
  if (!h.loading) return <Notice kind="warn">{h.error}</Notice>;
  const days = Math.min(h.stored, h.wanted);
  return (
    <section className="panel" role="status">
      <div className="panel-head"><h2>Loading real past prices</h2><span className="tag">{days} of {h.wanted} days</span></div>
      <Progress label="Past prices loaded" done={days / h.wanted} />
      <p className="muted">{h.stored < h.first_replay
        ? `You can start the first replay once ${h.first_replay} days are in. The engine uses the first ${h.first_replay - 1} to learn what is normal.`
        : "You can already replay the newest days."}{h.minutes_left !== null && ` About ${left(h.minutes_left)} left for all of them.`} You can close this page; the engine carries on.</p>
    </section>
  );
}
