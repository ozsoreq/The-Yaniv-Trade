"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import { Dialog, Failed } from "./ui";

/** Start again with another amount of pretend money. */
export function MoneyDialog({ title, path, about, money, onClose, done }: { title: string; path: string; about: string; money: number; onClose: () => void; done: () => Promise<void> }) {
  const [value, set] = useState(String(money));
  const { run, error, busy } = useAction();
  return (
    <Dialog title={title} onClose={onClose}>
      <form className="stack" onSubmit={async (e) => { e.preventDefault(); if (await run(async () => { await api.post(path, { money: Number(value) }); await done(); })) onClose(); }}>
        <p>{about}</p>
        <label className="field"><span>Amount, $</span><input type="number" min={1000} max={1000000} step={500} required value={value} data-first onChange={(e) => set(e.target.value)} /></label>
        <p className="tiny">Below about $10,000 many shares are too expensive for their part of the money, so there are fewer trades.</p>
        <Failed text={error} />
        <div className="row end"><button className="btn primary" disabled={busy}>Start again with this money</button></div>
      </form>
    </Dialog>
  );
}
