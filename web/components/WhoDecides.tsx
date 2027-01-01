"use client";

import type { ReactNode } from "react";
import { WHO, type Brain, type Plays } from "@/lib/plays";
import { Info, Notice, Seg } from "./ui";

/** The model, chart reading or the live model. */
export function WhoDecides({ brain, brains, by, onChange, children }: { brain: Brain; /** What can be chosen. */ brains: Brain[]; by?: Plays["by"]; onChange: (b: Brain) => void; children?: ReactNode }) {
  const charts = brain === "charts", live = brains.includes("live");
  return (
    <section className="panel" aria-label="Who decides"><div className="panel-head"><h2>Who decides <Info label="What these choices are"><p><b>Model:</b> it learned from past prices which stocks tend to rise at night. By day it follows fixed rules for strong rises.</p><p><b>Chart reading:</b> it uses no model by day. Minute by minute it reads 27 charts, and sees whether the market as a whole leans up. It buys index funds while it does, and sells when the lean is gone.</p>{live && <p><b>Live model:</b> by day a model decides too. Every ten minutes it says what it expects of 27 markets for the next hour, and buys those that should rise by clearly more than a trade costs.</p>}<p>At night the money of each works in the night strategy, whose stocks a model picks.</p><p>All of them only buy with the money that is there. Nothing is borrowed, and nothing is sold that is not owned.</p></Info></h2>
        <Seg label="Who decides" value={brain} options={brains.map((b) => [b, WHO[b]])} onChange={onChange} /></div>
      {charts && by === "lean" && <p>It buys four index funds, SPY, QQQ, SMH and XLK, while the market leans clearly up. On many days it makes a few trades, and on others none.</p>}
      {charts && by !== "lean" && <Notice>The engine still reads the charts by its older rules. In Fly, open the app and choose “Deploy now” to get the new ones.</Notice>}
      {brain === "live" && <p>A model decides by day too. Every ten minutes it says what it expects of 27 markets for the next hour, and buys the best ones. This is the newest choice, so give it some months before you judge it.</p>}
      {children}
    </section>
  );
}
