"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, message } from "./api";

/** Load something from the engine, optionally again every few seconds. Keeps the last good answer on failure. */
export function useData<T>(path: string | null, everyMs = 0) {
  const [state, set] = useState<{ path: string | null; data: T | null; error: string }>({ path, data: null, error: "" });
  const latest = useRef(0);
  const reload = useCallback(async () => {
    if (!path) return;
    const n = ++latest.current;
    try {
      const data = await api.get<T>(path);
      if (n === latest.current) set({ path, data, error: "" });
    } catch (e) {
      if (n === latest.current) set((s) => ({ path, data: s.path === path ? s.data : null, error: message(e) }));
    }
  }, [path]);
  useEffect(() => {
    void reload();
    if (!everyMs) return () => { latest.current++; };
    const id = setInterval(() => { if (!document.hidden) void reload(); }, everyMs);
    return () => { clearInterval(id); latest.current++; };
  }, [reload, everyMs]);
  return { data: state.path === path ? state.data : null, error: state.error, reload };
}

const read = <T,>(key: string): { version: number; value: T } | null => {
  try { return JSON.parse(sessionStorage.getItem(key) ?? "null"); } catch { return null; }
};

/** Unsaved edits of a document. They survive a reload, another screen and signing in again, until the saved version changes. */
export function useDraft<T>(name: string, saved: T | undefined, version: number | undefined) {
  const key = `yaniv-draft-${name}`;
  const [draft, set] = useState(() => read<T>(key));
  const edit = useCallback((value: T | null) => {
    const d = value === null || version === undefined ? null : { version, value };
    set(d);
    try { if (d) sessionStorage.setItem(key, JSON.stringify(d)); else sessionStorage.removeItem(key); } catch { /* storage is full or off: the edits stay on screen */ }
  }, [key, version]);
  return [draft && draft.version === version ? draft.value : saved ?? null, edit] as const;
}

/** Ask before leaving a screen that has unsaved edits, by a link in the app or by closing the tab. */
export function useUnsaved(dirty: boolean) {
  useEffect(() => {
    if (!dirty) return;
    const close = (e: BeforeUnloadEvent) => e.preventDefault();
    const click = (e: MouseEvent) => {
      const a = (e.target as Element).closest?.("a[href]");
      if (!a || a.getAttribute("target") || e.ctrlKey || e.metaKey || e.shiftKey) return;
      if (!window.confirm("Your changes are not saved yet. Leave this screen? They will still be here when you come back in this tab.")) { e.preventDefault(); e.stopPropagation(); }
    };
    window.addEventListener("beforeunload", close);
    document.addEventListener("click", click, true);
    return () => { window.removeEventListener("beforeunload", close); document.removeEventListener("click", click, true); };
  }, [dirty]);
}

/** Run an action once at a time, and keep its error for the page to show. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = useCallback(async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      return true;
    } catch (e) {
      setError(message(e));
      return false;
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, error, setError, run };
}
