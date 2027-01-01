"use client";

import type { ReactNode } from "react";
import { WHO, type Brain, type Style } from "@/lib/plays";
import { Info, Notice, Seg } from "./ui";

const HOW: Record<Style, { text: string; about: string }> = {
  charts: { text: "Clear moves", about: "It waits until the market leans clearly one way, and trades four index funds: SPY, QQQ, SMH and XLK. Two or three trades a day on average, and none on every third day. From 2019 to 2026 this alone made about 11% a year after costs, and about 58% together with the nights." },
  rush: { text: "Strong breaks", about: "It waits for a stronger lean, and for breaks with at least the usual volume, in the 19 markets that cost least to trade. About two trades a day. From 2019 to 2026 this alone made about 10% a year after costs, and about 58% together with the nights." },
  many: { text: "Many trades", about: "A small lean is enough, and it takes every break in the same four index funds. About five trades a day on average, and many more on a lively day. From 2019 to 2026 this alone made about 11% a year after costs, and about 58% together with the nights. With doubled costs it made less than the other two." },
};

/** The model or chart reading, and for chart reading what it waits for. */
export function WhoDecides({ brain, styles, by, onChange, children }: { brain: Brain; /** Which styles can be chosen here. */ styles: Style[]; by?: "balance"; onChange: (b: Brain) => void; children?: ReactNode }) {
  const charts = brain !== "model";
  return (
    <section className="panel" aria-label="Who decides"><div className="panel-head"><h2>Who decides <Info label="Model or chart reading"><p>The model learned from past prices what tends to follow.</p><p>Chart reading uses no model. It reads highs and lows, the balance point, support, resistance and shapes in 27 charts, minute by minute. It trades when one of them is broken while the market is out of balance, and closes the trade when the balance is back.</p><p>That is by day. At night the money of both works in the night strategy, whose stocks a model picks.</p></Info></h2>
        <Seg label="Who decides" value={charts ? "charts" : "model"} options={WHO} onChange={(b) => onChange(b === "model" ? b : styles[0])} /></div>
      {charts && styles.length > 1 && <Seg label="What it waits for" value={brain} options={styles.map((s) => [s, HOW[s].text])} onChange={onChange} />}
      {charts && by && <p>{HOW[brain].about}</p>}
      {charts && !by && <Notice>The engine still reads the charts by its older rules. In Fly, open the app and choose “Deploy now” to get the new ones.</Notice>}
      {children}
    </section>
  );
}

