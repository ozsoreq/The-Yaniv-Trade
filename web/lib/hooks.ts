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
