"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { day, monthYear } from "@/lib/format";
import { Icon } from "./ui";

const WEEK = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
const iso = (y: number, m: number, d: number) => new Date(Date.UTC(y, m, d)).toISOString().slice(0, 10);

/** Every day of a month such as "2026-12", with blanks before the first so that the weekdays line up. */
function cells(month: string): (string | null)[] {
  const [y, m] = [Number(month.slice(0, 4)), Number(month.slice(5, 7)) - 1];
  const blanks = new Date(Date.UTC(y, m, 1)).getUTCDay(), n = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
  return [...Array<null>(blanks).fill(null), ...Array.from({ length: n }, (_, i) => iso(y, m, i + 1))];
}

/** A calendar in which only `days` can be chosen. The days of the current range are shaded. */
export function DayPicker({ label, value, days, range, hint, onChange }: { label: string; value: string; days: string[]; range: [string, string]; hint: string; onChange: (d: string) => void }) {
  const [open, setOpen] = useState(false);
  const [month, setMonth] = useState("");
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const id = useId();
  const can = new Set(days);
  const months = [...new Set(days.map((d) => d.slice(0, 7)))];
  const at = months.indexOf(month);
  const focus = (d: string | undefined) => requestAnimationFrame(() => box.current?.querySelector<HTMLElement>(`[data-day="${d}"]`)?.focus());
  const show = () => {
    const d = can.has(value) ? value : days.at(-1)!;
    setMonth(d.slice(0, 7));
    setOpen(true);
    focus(d);
  };
  const close = () => { setOpen(false); button.current?.focus(); };
  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: globalThis.KeyboardEvent) => { if (e.key === "Escape") { setOpen(false); button.current?.focus(); } };
    document.addEventListener("keydown", esc);
    document.addEventListener("pointerdown", away);
    document.addEventListener("focusin", away);
    return () => { document.removeEventListener("keydown", esc); document.removeEventListener("pointerdown", away); document.removeEventListener("focusin", away); };
  }, [open]);
  const keys = (e: KeyboardEvent) => {
    const step = { ArrowLeft: -1, ArrowUp: -5, ArrowRight: 1, ArrowDown: 5 }[e.key]; // a week holds five trading days
    const now = days.indexOf((e.target as HTMLElement).dataset.day ?? "");
    if (!step || now < 0) return;
    e.preventDefault();
    const d = days[Math.max(0, Math.min(days.length - 1, now + step))];
    setMonth(d.slice(0, 7));
    focus(d);
  };
  return (
    <div className="field day-picker" ref={box} onKeyDown={keys}>
      <span id={`${id}l`}>{label}</span>
      <button ref={button} type="button" id={`${id}b`} className="day-button" disabled={!days.length} aria-haspopup="dialog" aria-expanded={open} aria-labelledby={`${id}l ${id}b`} onClick={() => (open ? close() : show())}>
        {can.has(value) ? day(value) : <span className="muted">No days yet</span>}<Icon name="calendar" /></button>
      {open && <div className="calendar" role="dialog" aria-label={label}>
        <div className="row between"><button type="button" className="icon-button" aria-label="Earlier month" disabled={at <= 0} onClick={() => setMonth(months[at - 1])}><Icon name="back" /></button>
          <b aria-live="polite">{monthYear(month)}</b>
          <button type="button" className="icon-button" aria-label="Later month" disabled={at < 0 || at >= months.length - 1} onClick={() => setMonth(months[at + 1])}><Icon name="next" /></button></div>
        <div className="days">{WEEK.map((w) => <span key={w} className="tiny" aria-hidden>{w}</span>)}
          {cells(month).map((d, i) => d ? <button key={d} type="button" data-day={d} disabled={!can.has(d)} aria-label={day(d)} aria-pressed={d === value}
            className={can.has(d) && d >= range[0] && d <= range[1] ? "in" : undefined} onClick={() => { onChange(d); close(); }}>{Number(d.slice(8))}</button> : <span key={i} />)}</div>
        <p className="tiny">{hint}</p>
      </div>}
    </div>
  );
}
