"use client";

import { useState } from "react";
import { FiveTest } from "@/components/FiveTest";
import { PlaysTest } from "@/components/PlaysTest";
import { useStatus } from "@/components/Shell";
import { Loading, Notice, Seg } from "@/components/ui";
import { useData } from "@/lib/hooks";
import type { PlayTestOptions } from "@/lib/plays";

type Kind = "plays" | "five";

export default function TestPage() {
  const { data: o, error } = useData<PlayTestOptions>("/plays/test/options", 15_000);
  const { status } = useStatus();
  const [picked, pick] = useState<Kind | null>(null);
  if (!o && !error) return <Loading />;
  if (!o) return error === "Not Found" ? <FiveTest tabs={null} /> : <Loading error={error} />; // an older engine only knows the five-minute trades
  const kind = picked ?? (o.from || !o.learning.waits_for?.keys ? "plays" : "five"); // made-up prices have nothing to learn from
  const tabs = <Seg label="What to test" value={kind} onChange={pick} options={[["plays", "Day and night strategies"], ["five", "Five-minute trades"]]} />;
  return kind === "plays" ? <PlaysTest o={o} tabs={tabs} />
    : <FiveTest tabs={<>{tabs}<Notice kind="warn">This tests the older five-minute trades, which lost money. It is not the model that Mock uses{status?.five_minutes ? " for the day and night strategies" : " now"}. To test that one, choose “Day and night strategies”.</Notice></>} />;
}
