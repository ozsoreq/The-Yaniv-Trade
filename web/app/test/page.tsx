"use client";

import { useState } from "react";
import { FiveTest } from "@/components/FiveTest";
import { PlaysTest } from "@/components/PlaysTest";
import { useStatus } from "@/components/Shell";
import { WhoDecides } from "@/components/WhoDecides";
import { Loading, Notice, Seg } from "@/components/ui";
import { useData } from "@/lib/hooks";
import type { Brain, PlayTestOptions } from "@/lib/plays";

type Kind = "plays" | "five";

/** How long a trade lasts, and who decides on it: the model or chart reading. */
export default function TestPage() {
  const { data: o, error } = useData<PlayTestOptions>("/plays/test/options", 15_000);
  const { data: charts } = useData<PlayTestOptions>("/charts/test/options", 15_000); // an older engine does not have it
  const { status } = useStatus();
  const [picked, pick] = useState<Kind | null>(null);
  const [long, setLong] = useState<Brain>("model");
  const [five, setFive] = useState<Brain>("many");
  if (!o && !error) return <Loading />;
  if (!o) return error === "Not Found" ? <FiveTest tabs={null} /> : <Loading error={error} />; // an older engine only knows the five-minute trades
  const kind = picked ?? (o.from || !o.learning.waits_for?.keys ? "plays" : "five"); // made-up prices have nothing to learn from
  const tabs = <Seg label="What to test" value={kind} onChange={pick} options={[["plays", "Longer trades"], ["five", "Five-minute trades"]]} />;
  const real = charts && (charts.from || !charts.learning.waits_for?.keys);
  if (kind === "plays") return <PlaysTest brain={charts ? long : "model"} model={o} charts={charts} tabs={<>{tabs}{charts && <WhoDecides brain={long} styles={["charts"]} onChange={setLong}>
    {long === "model" && <p>The model picks stocks for the night, and a second strategy follows strong moves by day.</p>}</WhoDecides>}</>} />;
  const can = real && charts.styles, brain = can ? five : "model";
  const all = <>{tabs}{can ? <WhoDecides brain={brain} styles={["many", "rush"]} onChange={setFive}>
      {brain === "model" && <p>This is the older five-minute model, which lost money. Mock uses it only when it is turned on there{status?.five_minutes ? ", which it is now" : ""}.</p>}</WhoDecides>
    : <Notice kind="warn">This tests the older five-minute trades, which lost money. It is not the model that Mock uses{status?.five_minutes ? " for the day and night strategies" : " now"}. To test that one, choose “Longer trades”.{charts && !charts.styles && " Five-minute trades with chart reading are ready: in Fly, open the app and choose “Deploy now” to get them here."}</Notice>}</>;
  return brain === "model" ? <FiveTest tabs={all} /> : <PlaysTest brain={brain} model={o} charts={charts} tabs={all} />;
}
