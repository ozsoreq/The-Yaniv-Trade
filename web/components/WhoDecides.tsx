"use client";

import type { ReactNode } from "react";
import { WHO, type Brain, type Style } from "@/lib/plays";
import { Info, Seg } from "./ui";

const HOW: Record<Style, { text: string; about: string }> = {
  charts: { text: "Until the close", about: "It trades a break only while nearly all 27 charts point the same way, and holds it until the close. One or two trades a day on average, and none on many days. From 2019 to 2026 this alone made about 5% a year after costs, and about 42% together with the nights." },
  rush: { text: "Five minutes, strong breaks", about: "It trades only breaks with at least four times the usual volume, in the 19 charts that cost least to trade, and closes each after five minutes. About two trades a day. From 2019 to 2026 this alone came out even after costs, and made about 35% a year together with the nights." },
  many: { text: "Five minutes, many trades", about: "It trades every break of QQQ and SPY, the two that cost least to trade, and closes each after five minutes. About 30 trades a day, at most 50. From 2019 to 2026 this alone lost about 13% a year, because of the costs: the trades themselves came out even. Together with the nights it made about 19% a year, less than the nights alone." },
};

/** The model or chart reading, and for chart reading how long it holds a trade. */
export function WhoDecides({ brain, styles, onChange, children }: { brain: Brain; /** Which styles can be chosen here. */ styles: Style[]; onChange: (b: Brain) => void; children?: ReactNode }) {
  const charts = brain !== "model";
  return (
    <section className="panel" aria-label="Who decides"><div className="panel-head"><h2>Who decides <Info label="Model or chart reading"><p>The model learned from past prices what tends to follow.</p><p>Chart reading uses no model. It reads highs and lows, the balance point, support, resistance and shapes in 27 charts, minute by minute, and trades when one of them is broken.</p><p>That is by day. At night the money of both works in the night strategy, whose stocks a model picks.</p></Info></h2>
        <Seg label="Who decides" value={charts ? "charts" : "model"} options={WHO} onChange={(b) => onChange(b === "model" ? b : styles[0])} /></div>
      {charts && styles.length > 1 && <Seg label="How long it holds a trade" value={brain} options={styles.map((s) => [s, HOW[s].text])} onChange={onChange} />}
      {charts && styles.length > 0 && <p>{HOW[brain].about}</p>}
      {children}
    </section>
  );
}

