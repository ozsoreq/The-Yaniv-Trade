"use client";

import { useEffect, useState } from "react";
import { CapabilityEditor, Locked, changed, effective } from "@/components/CapabilityEditor";
import { Changes } from "@/components/Changes";
import { StockSettings } from "@/components/OwnValues";
import { type RiskMode, type RiskModes, RiskPicker } from "@/components/RiskModes";
import { useStatus } from "@/components/Shell";
import { Failed, Head, Loading, Notice, TypeToConfirm } from "@/components/ui";
import { api } from "@/lib/api";
import { count, day } from "@/lib/format";
import { useAction, useData, useDraft, useUnsaved } from "@/lib/hooks";
import type { Capabilities, Change, SettingsDoc } from "@/lib/types";

export default function CapabilitiesPage() {
  const { data, error, reload } = useData<Capabilities>("/capabilities");
  const { status, reload: reloadStatus } = useStatus();
  const modes = useData<RiskModes>("/modes", 10_000); // an older engine does not have them, and then only the list is shown
  const [picked, pick] = useState<RiskMode | null>(null);
  const [doc, setDoc] = useDraft<SettingsDoc>("capabilities", data?.doc, data?.version);
  const [saved, setSaved] = useState<{ version: number; changes: Change[] } | null>(null);
  const [asking, setAsking] = useState(false);
  const action = useAction();
  const n = data && doc ? changed(data.doc, doc, data.meta, data.symbols) : 0;
  useUnsaved(n > 0);
  const current = modes.data?.current;
  useEffect(() => { if (current) void reload(); }, [current, reload]); // a mode can start by itself when the training is done
  if (!data || !doc || (!modes.data && !modes.error)) return <Loading error={error} />;
  const shown = !modes.data ? "custom" : picked ?? (n > 0 ? "custom" : modes.data.next ?? modes.data.current);
  const noStop = data.symbols.filter((s) => !effective(doc, s, "stop_loss").enabled && effective(data.doc, s, "stop_loss").enabled);
  const save = (confirm = "") => action.run(async () => {
    setSaved(await api.put("/capabilities", { doc, base_version: data.version, confirm }));
    setDoc(null);
    await Promise.all([reload(), reloadStatus(), modes.reload()]);
  });
  const used = async () => { pick(null); setDoc(null); setSaved(null); await Promise.all([reload(), reloadStatus(), modes.reload()]); };
  return (
    <>
      <Head title="Capabilities" actions={<span className="tag" title={data.versions[0]?.note}>Version {data.version}, {day(data.versions[0]?.created_at ?? "")}</span>}>Pick how much risk to take, or set everything yourself. Changes apply to new trades at once; open trades keep the rules they started with.</Head>
      {data.locked && <Locked />}
      {status?.five_minutes === false && <Notice>This page only steers the older five-minute trades, which are off now. The model and chart reading on the Mock screen have values of their own for every stock, and work them out again every evening. You can see them there.</Notice>}
      {saved && n === 0 && <section className="panel"><h2>Saved as version {saved.version}</h2>{saved.changes.length > 0 ? <Changes list={saved.changes} /> : <p className="muted">Which stocks have their own setting changed. No value is different now.</p>}</section>}
      {modes.data && <RiskPicker m={modes.data} shown={shown} onShow={pick} onUsed={used} locked={data.locked} live={data.mode === "live"} unsaved={n > 0} />}
      {shown === "custom" && <CapabilityEditor doc={doc} onChange={setDoc} meta={data.meta} symbols={data.symbols} locked={data.locked} />}
      <StockSettings version={data.version} />
      {shown === "custom" && (n > 0 || action.error) && <div className="savebar">
        <div className="stack tight" style={{ flex: 1 }}><b>{count(n, "unsaved change")}</b>{!asking && <Failed text={action.error} />}</div>
        <div className="row"><button className="btn" onClick={() => { setDoc(null); action.setError(""); }}>Undo</button>
          <button className="btn primary" disabled={action.busy || !n} onClick={() => (data.mode === "live" && noStop.length ? setAsking(true) : void save())}>Save</button></div>
      </div>}
      {asking && <TypeToConfirm danger title="Trade without a stop loss?" phrase="NO STOP LOSS" button="Save without a stop loss" error={action.error} onClose={() => setAsking(false)} onConfirm={save}>
        <Notice kind="bad">Nothing would limit a loss on {noStop.join(", ")} except the time limit and the daily limit of 1%. The position limit is halved for these stocks.</Notice></TypeToConfirm>}
    </>
  );
}
