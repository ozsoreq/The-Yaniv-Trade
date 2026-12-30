"use client";

import { useState } from "react";
import type { Capability, Param, SettingsDoc } from "@/lib/types";
import { Notice } from "./ui";

type Edit = (doc: SettingsDoc) => void;
const copy = (d: SettingsDoc): SettingsDoc => structuredClone(d);

function setAll(d: SettingsDoc, cap: string, key: string, v: unknown) {
  const n = copy(d);
  n.all[cap] = { ...n.all[cap], [key]: v };
  return n;
}
function setStock(d: SettingsDoc, sym: string, cap: string, key: string, v: unknown) {
  const n = copy(d);
  n.stocks[sym] = { ...n.stocks[sym], [cap]: { ...n.stocks[sym]?.[cap], [key]: v } };
  return n;
}
export const effective = (d: SettingsDoc, sym: string, cap: string) => ({ ...d.all[cap], ...d.stocks[sym]?.[cap] });
/** A stock has its own setting because someone chose it, even while it equals the one for all stocks. */
const hasOwn = (d: SettingsDoc, sym: string, cap: string) => Object.keys(d.stocks[sym]?.[cap] ?? {}).length > 0;

/** Count of settings that differ between two documents, for the save bar. */
export function changed(a: SettingsDoc, b: SettingsDoc, meta: Capability[], symbols: string[]) {
  let n = 0;
  for (const c of meta) for (const k of ["enabled", ...c.params.map((p) => p.key)]) {
    const all = a.all[c.key][k] !== b.all[c.key][k];
    if (all) n++;
    for (const s of symbols) {
      const x = effective(a, s, c.key)[k], y = effective(b, s, c.key)[k];
      const chosen = (d: SettingsDoc) => k in (d.stocks[s]?.[c.key] ?? {});
      if (chosen(a) !== chosen(b) && x === y) n++;
      else if (x !== y && !(all && x === a.all[c.key][k] && y === b.all[c.key][k])) n++;
    }
  }
  return n;
}

function ParamInput({ p, value, onChange, disabled, name, short = false }: { p: Param; value: unknown; onChange: (v: unknown) => void; disabled: boolean; name: string; short?: boolean }) {
  const [draft, setDraft] = useState<string | null>(null);
  if (p.min === 0 && p.max === 1 && p.step === 1) return <input type="checkbox" aria-label={name} checked={!!value} disabled={disabled} onChange={(e) => onChange(e.target.checked ? 1 : 0)} />;
  return (
    <span className="with-unit">
      {p.kind === "time"
        ? <input type="time" aria-label={name} value={String(value)} disabled={disabled} onChange={(e) => e.target.value && onChange(e.target.value)} />
        : <input type="number" aria-label={name} value={draft ?? String(value)} min={p.min ?? undefined} max={p.max ?? undefined} step={p.step ?? "any"} disabled={disabled}
          onChange={(e) => { setDraft(e.target.value); if (e.target.value !== "" && Number.isFinite(e.target.valueAsNumber)) onChange(e.target.valueAsNumber); }} onBlur={() => setDraft(null)} />}
      {!short && p.unit && <span className="small muted">{p.unit}</span>}
    </span>
  );
}

function Cap({ c, doc, onChange, symbols, locked }: { c: Capability; doc: SettingsDoc; onChange: Edit; symbols: string[]; locked: boolean }) {
  const own = symbols.filter((s) => hasOwn(doc, s, c.key));
  const [open, setOpen] = useState(false);
  const [more, setMore] = useState(false);
  const v = doc.all[c.key];
  const perStock = own.length > 0 || open;
  const special = own.filter((s) => Object.entries(doc.stocks[s][c.key]).some(([k, x]) => x !== v[k]));
  const equal = own.filter((s) => !special.includes(s));
  const range = c.key === "trades_a_day"; // two numbers that belong together, for all stocks at once
  const main = c.params.slice(0, range ? 2 : 1), rest = c.params.slice(main.length);
  const single = !range && !["close_eod", "phone_alerts", "weekly_retune"].includes(c.key);
  return (
    <div className={`cap ${v.enabled || perStock ? "" : "off"}`}>
      <input id={`cap-${c.key}`} type="checkbox" checked={!!v.enabled} disabled={locked} onChange={(e) => onChange(setAll(doc, c.key, "enabled", e.target.checked))} />
      <div className="cap-main"><label htmlFor={`cap-${c.key}`}>{c.label}</label><p className="muted">{c.what}</p>{c.warning && <p className="small">{c.warning}</p>}</div>
      <div className="cap-set">
        {main.map((p) => <span key={p.key} className="cap-pair"><span className="cap-label">{p.label}</span><ParamInput p={p} name={`${c.label}: ${p.label}`} value={v[p.key]} disabled={locked} onChange={(x) => onChange(setAll(doc, c.key, p.key, x))} /></span>)}
      </div>
      <div className="cap-scope">
        {rest.length > 0 && <button type="button" className="link small" aria-expanded={more} onClick={() => setMore(!more)}>{more ? "Fewer settings" : "More settings"}</button>}
        {single && <label className="switch"><input type="checkbox" checked={!perStock} disabled={locked} onChange={(e) => {
          setOpen(!e.target.checked);
          if (e.target.checked && own.length) {
            const n = copy(doc);
            for (const s of Object.values(n.stocks)) delete s[c.key];
            onChange(n);
          }
        }} /><i />Same for all stocks</label>}
      </div>
      {perStock && <div className="cap-more"><span className="small muted">{special.length > 0 && `Different for ${special.join(", ")}. `}{equal.length > 0 && `${equal.join(", ")} ${equal.length === 1 ? "has its" : "have their"} own setting, equal at the moment. `}{!own.length && "Set each stock on its own. "}<button type="button" className="link" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide stocks" : "Show stocks"}</button></span></div>}
      {(more && rest.length > 0 || open) && <div className="cap-more">
        {more && <div className="params">{rest.map((p) => <label key={p.key} className="field"><span>{p.label}</span><ParamInput p={p} name={`${c.label}: ${p.label}`} value={v[p.key]} disabled={locked} onChange={(x) => onChange(setAll(doc, c.key, p.key, x))} /></label>)}</div>}
        {open && <div className="inner-scroll"><table className="mid">
          <thead><tr><th>Stock</th><th>On</th>{c.params.map((p) => <th key={p.key}>{p.label}{p.unit && `, ${p.unit}`}</th>)}</tr></thead>
          <tbody>{symbols.map((s) => {
            const e = effective(doc, s, c.key);
            return <tr key={s}><td className="strong">{s}</td><td><input type="checkbox" aria-label={`${c.label} for ${s}`} checked={!!e.enabled} disabled={locked} onChange={(x) => onChange(setStock(doc, s, c.key, "enabled", x.target.checked))} /></td>
              {c.params.map((p) => <td key={p.key}><ParamInput p={p} short name={`${c.label} for ${s}: ${p.label}`} value={e[p.key]} disabled={locked} onChange={(x) => onChange(setStock(doc, s, c.key, p.key, x))} /></td>)}</tr>;
          })}</tbody></table></div>}
      </div>}
    </div>
  );
}

export function CapabilityEditor({ doc, onChange, meta, symbols, locked = false }: { doc: SettingsDoc; onChange: Edit; meta: Capability[]; symbols: string[]; locked?: boolean }) {
  const groups = [...new Set(meta.map((c) => c.group))];
  const of = (g: string) => meta.filter((c) => c.group === g);
  return <>{groups.map((g) => <section className="panel" key={g}><div className="panel-head"><h2>{g}</h2><span className="tag">{of(g).filter((c) => doc.all[c.key].enabled).length} of {of(g).length} on</span></div><div className="caps">{of(g).map((c) => <Cap key={c.key} c={c} doc={doc} onChange={onChange} symbols={symbols} locked={locked} />)}</div></section>)}</>;
}

export const Locked = () => <Notice kind="warn">Settings are locked while the mock trial runs, so all 20 days test the same setup.</Notice>;
