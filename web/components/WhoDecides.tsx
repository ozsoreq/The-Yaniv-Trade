"use client";

import type { ReactNode } from "react";
import { WHO, type Brain, type Plays } from "@/lib/plays";
import { Info, Notice, Seg } from "./ui";

/** The model or chart reading. */
export function WhoDecides({ brain, by, onChange, children }: { brain: Brain; by?: Plays["by"]; onChange: (b: Brain) => void; children?: ReactNode }) {
  const charts = brain !== "model";
  return (
    <section className="panel" aria-label="Who decides"><div className="panel-head"><h2>Who decides <Info label="Model or chart reading"><p>The model learned from past prices what tends to follow.</p><p>Chart reading uses no model. Minute by minute it reads 27 charts, and sees whether the market as a whole leans up. It buys index funds while it does, and sells when the lean is gone.</p><p>That is by day. At night the money of both works in the night strategy, whose stocks a model picks.</p><p>Both only buy with the money that is there. Nothing is borrowed, and nothing is sold that is not owned.</p></Info></h2>
        <Seg label="Who decides" value={charts ? "charts" : "model"} options={WHO} onChange={onChange} /></div>
      {charts && by === "lean" && <p>It buys four index funds, SPY, QQQ, SMH and XLK, while the market leans clearly up. On many days it makes a few trades, and on others none.</p>}
      {charts && by !== "lean" && <Notice>The engine still reads the charts by its older rules. In Fly, open the app and choose “Deploy now” to get the new ones.</Notice>}
      {children}
    </section>
  );
}
