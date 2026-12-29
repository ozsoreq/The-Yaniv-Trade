"use client";

import Link from "next/link";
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
  money: <path d="M8 1.6v12.8M11 4.6C10.5 3.6 9.4 3.2 8 3.2c-1.7 0-3 .8-3 2.3 0 3.2 6.200 1.6 6.200 4.9 0 1.5-1.4 2.4-3.2 2.4-1.6 0-2.900-.6-3.300-1.800" />,
  live: <path d="M1.8 8h2.7l2-4.8 3 9.6 2-4.8h2.7" />,
  caps: <path d="M2 4.5h6.5M12.5 4.5H14M2 11.5h1.5M7.5 11.5H14M10.5 2.7v3.6M5.5 9.7v3.6" />,
  stocks: <path d="M4.5 2v2M4.5 10v3M3 4h3v6H3zM11.5 3v3M11.5 11v3M10 6h3v5h-3z" />,
  chart: <path d="M2 2v12h12M5 10.5l2.8-3.3 2.2 1.8L14 4.5" />,
  control: <path d="M8 1.8l5.2 2v3.7c0 3.2-2.1 5.6-5.2 6.7-3.1-1.1-5.2-3.5-5.2-6.7V3.8zM5.8 8l1.6 1.6 2.9-3.2" />,
  sun: <path d="M8 5a3 3 0 100 6 3 3 0 000-6zM8 1.2v1.3M8 13.5v1.3M1.2 8h1.3M13.5 8h1.3M3.2 3.2l.9.9M11.9 11.9l.9.9M3.2 12.8l.9-.9M11.9 4.1l.9-.9" />,
  moon: <path d="M13.5 9.6A5.8 5.8 0 016.4 2.5a5.8 5.8 0 107.1 7.1z" />,
  auto: <path d="M2 3h12v8H2zM6 14h4M8 11v3" />,
  next: <path d="M6.5 3.5L11 8l-4.5 4.5" />,
  calendar: <path d="M2.5 4.5h11v9h-11zM2.5 7.5h11M5.5 2.5v3M10.5 2.5v3" />,
  back: <path d="M9.5 3.5L5 8l4.5 4.5" />,
  down: <path d="M4 6.5l4 4 4-4" />,
  coach: <path d="M1.5 6L8 3l6.500 3L8 9zM4.500 7.500v3.500c1 1 2.200 1.500 3.500 1.500s2.500-.5 3.500-1.500V7.500M14.500 6v4" />,
  test: <path d="M6 2v4L2.8 12.2A1.2 1.2 0 003.9 14h8.2a1.2 1.2 0 001.1-1.8L10 6V2M5 2h6M4.6 10h6.8" />,
};
export const Icon = ({ name, color = "currentColor", size = 16 }: { name: string; color?: string; size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden>{PATHS[name]}</svg>
);
/** An icon that explains something in a floating box: on hover, with the keyboard, or with a tap. */
export function Info({ label, children }: { label: string; children: ReactNode }) {
  const [hover, setHover] = useState(false);
  const [pinned, setPinned] = useState(false);
  const id = useId();
  const box = useRef<HTMLSpanElement>(null);
  const open = hover || pinned;
  const close = () => { setHover(false); setPinned(false); };
  useEffect(() => {
    if (!open) return;
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    const press = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) close(); };
    document.addEventListener("keydown", key);
    document.addEventListener("pointerdown", press);
    return () => { document.removeEventListener("keydown", key); document.removeEventListener("pointerdown", press); };
  }, [open]);
  return (
    <span ref={box} className="info" onPointerEnter={(e) => { if (e.pointerType === "mouse") setHover(true); }} onPointerLeave={(e) => { if (e.pointerType === "mouse") setHover(false); }}
      onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setPinned(false); }}>
      <button type="button" aria-label={label} aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setPinned(!pinned)}><Icon name="info" size={17} /></button>
      {open && <div className="info-box" id={id} role="note">{children}</div>}
    </span>
  );
}
export const Pass = ({ ok }: { ok: boolean | null }) => (
  <><Icon name={ok === null ? "wait" : ok ? "ok" : "no"} color={ok === null ? "var(--ink-3)" : ok ? "var(--good-mark)" : "var(--bad-mark)"} />
    <span className="sr">{ok === null ? "Not done yet" : ok ? "Passed" : "Not passed"}</span></>
);

export function Notice({ kind = "", children }: { kind?: "" | "bad" | "warn"; children: ReactNode }) {
  return <div className={`notice ${kind}`} role={kind === "bad" ? "alert" : undefined}><Icon name={kind === "" ? "info" : "warn"} /><div>{children}</div></div>;
}
export const Failed = ({ text }: { text: string }) => (text ? <Notice kind="bad">{text}</Notice> : null);
export const Loading = ({ error }: { error?: string }) => (error ? <Failed text={error} /> : <div className="skeleton" role="status"><span className="sr">Loading</span><i /><i /><i /></div>);

/** What a test is, in one strip: always on screen, and short enough to leave the room to the result. */
export const TestFacts = ({ madeUp }: { madeUp: boolean }) => (
  <div className="test-facts">
    <p><Icon name="test" /><span><b>Pretend money and pretend orders.</b> Nothing here reaches the broker.</span></p>
    {madeUp && <p className="made-up"><Icon name="warn" /><span><b>Made-up prices.</b> They say nothing about whether the strategy makes money.</span></p>}
  </div>
);

/** The title of a screen, with the way back above it and its actions on the right. */
export const Head = ({ title, back, actions, children }: { title: string; back?: [string, string]; actions?: ReactNode; children?: ReactNode }) => (
  <div className="head"><div>{back && <Link href={back[0]} className="back"><Icon name="back" size={14} />{back[1]}</Link>}<h1>{title}</h1>{children && <p className="muted">{children}</p>}</div>
    {actions && <div className="row head-actions">{actions}</div>}</div>
);

/** The numbers of a set of trades: the one that matters most, then the ones that explain it. */
type Figure = { label: string; value: string; note?: ReactNode; tone?: string };
export const Figures = ({ main, rest }: { main: Figure; rest: Figure[] }) => (
  <dl className="figures">{[main, ...rest].map((f, i) => <div key={f.label} className={i ? "figure" : "figure main"}><dt>{f.label}</dt><dd className={`figure-v ${f.tone ?? ""}`}>{f.value}</dd><dd className="figure-n">{f.note}</dd></div>)}</dl>
);

export const FigureRow = ({ figures }: { figures: Figure[] }) => (
  <dl className="figures more">{figures.map((f) => <div key={f.label} className="figure"><dt>{f.label}</dt><dd className={`figure-v ${f.tone ?? ""}`}>{f.value}</dd><dd className="figure-n">{f.note}</dd></div>)}</dl>
);

export const Progress = ({ done, label, marks = 0 }: { done: number; label: string; marks?: number }) => (
  <div className="progress" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(done * 100)}>
    <i style={{ transform: `scaleX(${done})` }} />{Array.from({ length: marks }, (_, i) => <u key={i} style={{ left: `${((i + 1) / (marks + 1)) * 100}%` }} />)}
  </div>
);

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

/** Parts of one screen. On a narrow screen the row slides sideways and keeps the chosen part in view. */
export function Tabs<T extends string>({ value, options, onChange, label }: { value: T; options: [T, string][]; onChange: (v: T) => void; label: string }) {
  return <div className="tabs" role="group" aria-label={label}>{options.map(([k, text]) => <button key={k} type="button" aria-pressed={k === value}
    onClick={(e) => { onChange(k); e.currentTarget.scrollIntoView({ block: "nearest", inline: "center" }); }}>{text}</button>)}</div>;
}
