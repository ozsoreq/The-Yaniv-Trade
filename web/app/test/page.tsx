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

/** How long a trade lasts, and who decides on it: the model, chart reading or the live model. */
export default function TestPage() {
  const { data: o, error } = useData<PlayTestOptions>("/plays/test/options", 15_000);
  const { data: charts } = useData<PlayTestOptions>("/charts/test/options", 15_000); // an older engine does not have it
  const { data: live } = useData<PlayTestOptions>("/live-model/test/options", 15_000);
  const { status } = useStatus();
  const [picked, pick] = useState<Kind | null>(null);
  const [long, setLong] = useState<Brain>("model");
  if (!o && !error) return <Loading />;
  if (!o) return error === "Not Found" ? <FiveTest tabs={null} /> : <Loading error={error} />; // an older engine only knows the five-minute trades
  const kind = picked ?? (o.from || !o.learning.waits_for?.keys ? "plays" : "five"); // made-up prices have nothing to learn from
  const tabs = <Seg label="What to test" value={kind} onChange={pick} options={[["plays", "Longer trades"], ["five", "Five-minute trades"]]} />;
  if (kind === "plays") return <PlaysTest brain={charts ? long : "model"} options={{ model: o, ...(charts && { charts }), ...(live && { live }) }} tabs={<>{tabs}{charts && <WhoDecides brain={long} brains={["model", "charts", ...(live ? ["live" as const] : [])]} by={charts.by} onChange={setLong}>
    {long === "model" && <p>The model picks stocks for the night, and a second strategy follows strong rises by day.</p>}</WhoDecides>}</>} />;
  return <FiveTest tabs={<>{tabs}<Notice kind="warn">This tests the older five-minute trades, which lost money. Mock uses them only when they are turned on there{status?.five_minutes ? ", which they are now" : ""}. The model, chart reading and the live model are under “Longer trades”. Chart reading does not close trades after five minutes any more, because that lost money in every way that was tried.</Notice></>} />;
}
