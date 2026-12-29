"use client";

import { useEffect, useState } from "react";
import { count, modeName, num, nyDay } from "@/lib/format";
import { useData } from "@/lib/hooks";
import type { Channel } from "@/lib/socket";
import type { Mode, Results, Status } from "@/lib/types";
import { Analytics } from "./Analytics";
import { Failed, Seg } from "./ui";

type Period = "0" | "30" | "90" | "all";

/** Performance of the mock or live session, from the stored trades, so it is there when the market is closed too. */
export function LivePerformance({ mode, status, live }: { mode: Mode; status: Status; live: Channel | null }) {
  const [picked, pick] = useState<Period | null>(null);
  const period = picked ?? (live && status.running ? "0" : "30");
  const start = period === "all" ? "" : `&start=${nyDay(status.now - Number(period) * 86400)}`;
  const { data: r, error, reload } = useData<Results>(`/results?mode=${mode}${start}`, 30_000);
  const finished = live?.trades.length ?? 0;
  useEffect(() => { // a trade reaches the database a moment after it closes
    if (!finished) return;
    const id = setTimeout(() => void reload(), 1500);
    return () => clearTimeout(id);
  }, [finished, reload]);
  const v = live?.view;
  const today = v ? v.equity - v.pnl : null;
  const money = period === "0" && today ? today : r?.days[0]?.start_equity || today;
  const balance = v ? v.equity : r?.days.at(-1)?.end_equity ?? null;
  return (
    <>
      {error && !r && <Failed text={error} />}
      <Analytics trades={r?.trades ?? NONE} startMoney={money} balance={balance} open={v ? v.positions.reduce((s, p) => s + p.pnl, 0) : null}
        tools={<div className="row between"><span className={`tag ${mode === "live" ? "bad" : ""}`}>{mode === "live" ? "Real money" : "Pretend money"}</span><Seg label="Period" value={period} onChange={pick} options={[["0", "Today"], ["30", "30 days"], ["90", "90 days"], ["all", "All"]]} /></div>}
        weights={status.weights?.kind}
        note={r && r.count > r.trades.length ? `From the newest ${num(r.trades.length)} of ${count(r.count, "trade")}.` : undefined}
        empty={!r ? "Loading…" : period === "0" ? "No finished trades today. The numbers fill in with the first one." : `No ${modeName(mode)} trades in this period yet. To see numbers now, replay a past day on the Test screen.`} />
    </>
  );
}
const NONE: Results["trades"] = [];
