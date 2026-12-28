"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, getToken } from "@/lib/api";
import { il, ny, signed, tone, weekday } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import { useChannel, type Channel } from "@/lib/socket";
import type { Status } from "@/lib/types";
import { Login } from "./Login";
import { Failed, Icon, Notice, TypeToConfirm } from "./ui";

/** What the top bar shows while a test is open, in place of the paper or live session. */
export type TestBar = { profit: number | null; killed: boolean; running: boolean; kill: () => Promise<unknown>; rearm: () => Promise<unknown> };

const StatusCtx = createContext<{ status: Status | null; reload: () => Promise<void> }>({ status: null, reload: async () => {} });
const LiveCtx = createContext<(Channel & { connected: boolean }) | null>(null);
const BarCtx = createContext<(b: TestBar | null) => void>(() => {});
export const useStatus = () => useContext(StatusCtx);
export const useLive = () => useContext(LiveCtx)!;

export function useTestBar(b: TestBar | null) {
  const set = useContext(BarCtx);
  useEffect(() => { set(b); }, [set, b]);
  useEffect(() => () => set(null), [set]);
}

const NAV = [["/", "Live"], ["/capabilities", "Capabilities"], ["/stocks", "Stocks"], ["/results", "Results"], ["/test", "Test"]] as const;

export function Shell({ children }: { children: ReactNode }) {
  const [auth, setAuth] = useState<"asking" | "in" | "out">("asking");
  const [hasPasskey, setHas] = useState(true);
  const [waking, setWaking] = useState("");

  useEffect(() => {
    let over = false;
    const ask = async () => {
      try {
        const s = await api.get<{ login_needed: boolean; has_passkey: boolean }>("/auth/status");
        if (over) return;
        setHas(s.has_passkey);
        setWaking("");
        setAuth(!s.login_needed || getToken() ? "in" : "out");
      } catch (e) {
        if (over) return;
        setWaking(e instanceof Error ? e.message : "The engine did not answer.");
        setTimeout(ask, 2500);
      }
    };
    void ask();
    window.addEventListener("yaniv-auth", ask);
    return () => { over = true; window.removeEventListener("yaniv-auth", ask); };
  }, []);

  if (auth === "asking") return <div className="login"><div className="empty" role="status"><h1>Starting the engine</h1><p>{waking ? "It sleeps when there is nothing to do, and takes a few seconds to start." : "Connecting…"}</p></div></div>;
  if (auth === "out") return <Login first={!hasPasskey} />;
  return <Inside>{children}</Inside>;
}

function Inside({ children }: { children: ReactNode }) {
  const { data: status, error, reload } = useData<Status>("/status", 10_000);
  const live = useChannel("live");
  const [bar, setBar] = useState<TestBar | null>(null);
  const ctx = useMemo(() => ({ status, reload }), [status, reload]);
  return (
    <StatusCtx.Provider value={ctx}><LiveCtx.Provider value={live}><BarCtx.Provider value={setBar}>
      <TopBar status={status} live={live} test={bar} reload={reload} />
      <main>
        {error && <Failed text={error} />}
        {status && !status.db_ok && <Notice kind="bad">The database does not answer. No new trades are opened until it is back. Open trades still close as planned, and {status.records_waiting} records are waiting to be saved.</Notice>}
        {children}
      </main>
    </BarCtx.Provider></LiveCtx.Provider></StatusCtx.Provider>
  );
}

function Clock() {
  const [now, set] = useState(0);
  useEffect(() => {
    const f = () => set(Math.floor(Date.now() / 1000));
    f();
    const id = setInterval(f, 1000);
    return () => clearInterval(id);
  }, []);
  if (!now) return null;
  return <div className="clock" title={weekday(now)}><span>{ny(now)} New York</span><span className="muted">{il(now)} Israel</span></div>;
}

function TopBar({ status, live, test, reload }: { status: Status | null; live: Channel; test: TestBar | null; reload: () => Promise<void> }) {
  const path = usePathname();
  const [asking, setAsking] = useState(false);
  const { error, run, setError, busy } = useAction();
  const onTest = path.startsWith("/test");
  const mode = onTest ? "test" : status?.mode ?? "paper";
  const killed = test ? test.killed : live.view?.killed || status?.killed || false;
  const profit = onTest ? test?.profit ?? null : live.view ? live.view.pnl : status ? status.today?.net ?? 0 : null;
  const real = async () => { await api.post("/kill"); await reload(); };
  const showKill = !onTest || test?.running;
  return (
    <header className={`bar ${mode}`}>
      <div className="bar-in">
        <Link href="/control" className={`badge mode-${mode}`} title="Modes, gates, weights, prices and the change log">{mode.toUpperCase()}</Link>
        <nav className="nav" aria-label="Screens">{NAV.map(([href, text]) => (
          <Link key={href} href={href} aria-current={(href === "/" ? path === "/" : path.startsWith(href)) ? "page" : undefined}>{text}</Link>
        ))}</nav>
        <div className="bar-right">
          <Clock />
          {profit !== null && <div className="profit" title={onTest ? "Pretend profit of this test, after costs" : "Profit after costs"}><span className="tiny">{onTest ? "This test" : "Today, after costs"}</span><b className={tone(profit)}>{signed(profit)}</b></div>}
          {showKill && (killed
            ? <button className="btn outline-danger" disabled={busy} onClick={() => (test ? void run(test.rearm) : setAsking(true))}><Icon name="stop" />Stopped. Resume</button>
            : <button className="btn danger" disabled={busy} title="Closes every position, cancels every order, and stays stopped" onClick={() => void run(test ? test.kill : real)}><Icon name="stop" />{test ? "Kill switch, test" : "Kill switch"}</button>)}
          {onTest && status?.mode === "live" && status.running && !live.view?.killed && <button className="btn danger" onClick={() => void run(real)}><Icon name="stop" />Kill switch, LIVE</button>}
        </div>
      </div>
      {error && <div className="bar-in" style={{ paddingBottom: 10 }}><Notice kind="bad">{error} <button className="link" onClick={() => setError("")}>Dismiss</button></Notice></div>}
      {asking && (
        <TypeToConfirm title="Release the kill switch" phrase="RESUME" button="Resume trading" onClose={() => setAsking(false)}
          onConfirm={(confirm) => run(async () => { await api.post("/rearm", { confirm }); await reload(); })}>
          <p>The engine may open new trades again right away, in {status?.mode === "live" ? "live mode with real money" : "paper mode"}.</p>
        </TypeToConfirm>
      )}
    </header>
  );
}
