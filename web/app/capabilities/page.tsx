"use client";

import { useEffect, useState } from "react";
import { CapabilityEditor, Locked, changed, effective } from "@/components/CapabilityEditor";
import { Changes } from "@/components/Changes";
import { useStatus } from "@/components/Shell";
import { Failed, Loading, Notice, TypeToConfirm } from "@/components/ui";
import { api } from "@/lib/api";
import { count, day } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import type { Capabilities, Change, SettingsDoc } from "@/lib/types";

export default function CapabilitiesPage() {
  const { data, error, reload } = useData<Capabilities>("/capabilities");
  const { reload: reloadStatus } = useStatus();
  const [doc, setDoc] = useState<SettingsDoc | null>(null);
  const [saved, setSaved] = useState<{ version: number; changes: Change[] } | null>(null);
  const [asking, setAsking] = useState(false);
  const action = useAction();
  useEffect(() => { if (data) setDoc(data.doc); }, [data]);
  const n = data && doc ? changed(data.doc, doc, data.meta, data.symbols) : 0;
  useEffect(() => {
    if (!n) return;
    const f = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", f);
    return () => window.removeEventListener("beforeunload", f);
  }, [n]);
  if (!data || !doc) return <Loading error={error} />;
  const noStop = data.symbols.filter((s) => !effective(doc, s, "stop_loss").enabled && effective(data.doc, s, "stop_loss").enabled);
  const save = (confirm = "") => action.run(async () => {
    setSaved(await api.put("/capabilities", { doc, base_version: data.version, confirm }));
    await Promise.all([reload(), reloadStatus()]);
  });
  return (
    <>
      <div className="head"><div><h1>Capabilities</h1><p className="muted">Tick what the system may do. Changes apply to new trades at once; open trades keep the rules they started with.</p></div>
        <span className="tag" title={data.versions[0]?.note}>Version {data.version}, {day(data.versions[0]?.created_at ?? "")}</span></div>
      {data.locked && <Locked />}
      {saved && saved.changes.length > 0 && n === 0 && <section className="panel"><h2>Saved as version {saved.version}</h2><Changes list={saved.changes} /></section>}
      <CapabilityEditor doc={doc} onChange={setDoc} meta={data.meta} symbols={data.symbols} locked={data.locked} />
      {(n > 0 || action.error) && <div className="savebar">
        <div className="stack tight" style={{ flex: 1 }}><b>{count(n, "unsaved change")}</b><Failed text={action.error} /></div>
        <div className="row"><button className="btn" onClick={() => { setDoc(data.doc); action.setError(""); }}>Undo</button>
          <button className="btn primary" disabled={action.busy || !n} onClick={() => (data.mode === "live" && noStop.length ? setAsking(true) : void save())}>Save</button></div>
      </div>}
      {asking && <TypeToConfirm danger title="Trade without a stop loss?" phrase="NO STOP LOSS" button="Save without a stop loss" onClose={() => setAsking(false)} onConfirm={save}>
        <Notice kind="bad">Nothing would limit a loss on {noStop.join(", ")} except the time limit and the daily limit of 1%. The position limit is halved for these stocks.</Notice></TypeToConfirm>}
    </>
  );
}
