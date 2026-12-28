"use client";

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { il, ny } from "@/lib/format";

const PATHS: Record<string, ReactNode> = {
  ok: <path d="M3.5 8.5l3 3 6-7" />,
  no: <path d="M4 4l8 8M12 4l-8 8" />,
  wait: <circle cx="8" cy="8" r="5" />,
  warn: <path d="M8 2.2L14.5 13.5h-13zM8 6.5v3.2M8 11.6v.1" />,
  info: <path d="M8 1.8a6.2 6.2 0 100 12.4A6.2 6.2 0 008 1.8zM8 7.3v3.6M8 5v.1" />,
  stop: <path d="M5.3 1.8h5.4l3.5 3.5v5.4l-3.5 3.5H5.3l-3.5-3.5V5.3zM5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4" />,
  play: <path d="M5 3l8 5-8 5z" />,
  pause: <path d="M5.5 3v10M10.5 3v10" />,
  live: <path d="M1.8 8h2.7l2-4.8 3 9.6 2-4.8h2.7" />,
  caps: <path d="M2 4.5h6.5M12.5 4.5H14M2 11.5h1.5M7.5 11.5H14M10.5 2.7v3.6M5.5 9.7v3.6" />,
  stocks: <path d="M4.5 2v2M4.5 10v3M3 4h3v6H3zM11.5 3v3M11.5 11v3M10 6h3v5h-3z" />,
  chart: <path d="M2 2v12h12M5 10.5l2.8-3.3 2.2 1.8L14 4.5" />,
  control: <path d="M8 1.8l5.2 2v3.7c0 3.2-2.1 5.6-5.2 6.7-3.1-1.1-5.2-3.5-5.2-6.7V3.8zM5.8 8l1.6 1.6 2.9-3.2" />,
  sun: <path d="M8 5a3 3 0 100 6 3 3 0 000-6zM8 1.2v1.3M8 13.5v1.3M1.2 8h1.3M13.5 8h1.3M3.2 3.2l.9.9M11.9 11.9l.9.9M3.2 12.8l.9-.9M11.9 4.1l.9-.9" />,
  moon: <path d="M13.5 9.6A5.8 5.8 0 016.4 2.5a5.8 5.8 0 107.1 7.1z" />,
  auto: <path d="M2 3h12v8H2zM6 14h4M8 11v3" />,
  test: <path d="M6 2v4L2.8 12.2A1.2 1.2 0 003.9 14h8.2a1.2 1.2 0 001.1-1.8L10 6V2M5 2h6M4.6 10h6.8" />,
};
export const Icon = ({ name, color = "currentColor", size = 16 }: { name: string; color?: string; size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden>{PATHS[name]}</svg>
);
export const Pass = ({ ok }: { ok: boolean | null }) => (
  <><Icon name={ok === null ? "wait" : ok ? "ok" : "no"} color={ok === null ? "var(--ink-3)" : ok ? "var(--good-mark)" : "var(--bad-mark)"} />
    <span className="sr">{ok === null ? "Not done yet" : ok ? "Passed" : "Not passed"}</span></>
);

export function Notice({ kind = "", icon, children }: { kind?: "" | "bad" | "warn" | "test"; icon?: string; children: ReactNode }) {
  return <div className={`notice ${kind}`} role={kind === "bad" ? "alert" : undefined}><Icon name={icon ?? (kind === "" ? "info" : kind === "test" ? "test" : "warn")} /><div>{children}</div></div>;
}
export const Failed = ({ text }: { text: string }) => (text ? <Notice kind="bad">{text}</Notice> : null);
export const Loading = ({ error }: { error?: string }) => (error ? <Failed text={error} /> : <div className="empty" role="status">Loading…</div>);
export const MadeUp = () => <Notice kind="warn">These prices are made up. They show how the app works, and say nothing about whether the strategy makes money.</Notice>;

export function Stat({ label, value, tone = "", note }: { label: string; value: ReactNode; tone?: string; note?: ReactNode }) {
  return <div className="stat"><dt>{label}</dt><dd className={tone}>{value}</dd>{note && <dd>{note}</dd>}</div>;
}

/** New York time with Israel time beside it. */
export const Time = ({ ts, seconds = true }: { ts: number; seconds?: boolean }) => (
  <time dateTime={new Date(ts * 1000).toISOString()} title={`${ny(ts)} New York, ${il(ts)} Israel`}>{ny(ts, seconds)}</time>
);

export function Dialog({ title, onClose, children, big = false }: { title: string; onClose: () => void; children: ReactNode; big?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const d = ref.current;
    if (!d || d.open) return;
    d.showModal();
    d.querySelector<HTMLElement>("[data-first]")?.focus();
  }, []);
  return (
    <dialog ref={ref} className={big ? "big" : ""} aria-labelledby={id} onClose={onClose} onClick={(e) => { if (e.target === ref.current) ref.current?.close(); }}>
      <div><div className="row between"><h2 id={id}>{title}</h2><button className="btn small" onClick={() => ref.current?.close()}>Close</button></div>{children}</div>
    </dialog>
  );
}

/** A question with one button. For steps that a slip of the finger should not take. */
export function Confirm({ title, button, error = "", onConfirm, onClose, children }: { title: string; button: string; error?: string; onConfirm: () => Promise<boolean>; onClose: () => void; children: ReactNode }) {
  const [busy, setBusy] = useState(false);
  return (
    <Dialog title={title} onClose={onClose}>
      {children}
      <Failed text={error} />
      <div className="row end"><button className="btn primary" disabled={busy} data-first onClick={async () => { setBusy(true); if (await onConfirm()) onClose(); else setBusy(false); }}>{button}</button></div>
    </Dialog>
  );
}

/** Asks the user to type a phrase before something important happens. */
export function TypeToConfirm({ title, phrase, button, error, onConfirm, onClose, children, danger = false }: {
  title: string; phrase: string; button: string; error: string; onConfirm: (typed: string) => Promise<boolean>; onClose: () => void; children: ReactNode; danger?: boolean;
}) {
  const [typed, set] = useState("");
  const [busy, setBusy] = useState(false);
  const ok = typed.trim().toUpperCase() === phrase;
  return (
    <Dialog title={title} onClose={onClose}>
      {children}
      <form className="stack" onSubmit={async (e) => {
        e.preventDefault();
        if (!ok || busy) return;
        setBusy(true);
        if (await onConfirm(typed)) onClose();
        setBusy(false);
      }}>
        <label className="field"><span>Type {phrase} to confirm</span><input type="text" value={typed} onChange={(e) => set(e.target.value)} data-first autoComplete="off" autoCapitalize="characters" /></label>
        <Failed text={error} />
        <div className="row end"><button className={`btn ${danger ? "danger" : "primary"}`} disabled={!ok || busy}>{button}</button></div>
      </form>
    </Dialog>
  );
}

export const Seg = <T extends string>({ value, options, onChange, label }: { value: T; options: [T, string][]; onChange: (v: T) => void; label: string }) => (
  <div className="seg" role="group" aria-label={label}>{options.map(([k, text]) => <button key={k} type="button" aria-pressed={k === value} onClick={() => onChange(k)}>{text}</button>)}</div>
);
