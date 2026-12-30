"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { KEY, api, getToken } from "@/lib/api";
import { il, modeName, ny, signed, tone, weekday } from "@/lib/format";
import { useAction, useData } from "@/lib/hooks";
import { useChannel, type Channel } from "@/lib/socket";
import type { Status } from "@/lib/types";
import { Login } from "./Login";
import { Logo } from "./Logo";
import { Waking } from "./Waking";
import { Failed, Icon, Notice, TypeToConfirm } from "./ui";

/** What the top bar shows while a test is open, in place of the mock or live session. */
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

const NAV = [["/test", "Test", "test"], ["/mock", "Mock", "live"], ["/live", "Live", "money"], ["/results", "Results", "chart"], ["/coach", "Coach", "coach"], ["/stocks", "Stocks", "stocks"], ["/capabilities", "Capabilities", "caps"], ["/control", "Control", "control"]] as const;

const THEMES = [["", "auto", "Same as this device"], ["light", "sun", "Light"], ["dark", "moon", "Dark"]] as const;
/** Dark unless another choice was made in this browser: light, or whatever the device uses. */
function useTheme() {
  const [theme, set] = useState("dark");
  useEffect(() => { try { set(localStorage.getItem("yaniv-theme") ?? "dark"); } catch { /* storage is off: it stays dark */ } }, []);
  useEffect(() => { if (theme) document.documentElement.dataset.theme = theme; else delete document.documentElement.dataset.theme; }, [theme]);
  return [theme, (t: string) => { set(t); try { localStorage.setItem("yaniv-theme", t); } catch { /* it lasts until the page closes */ } }] as const;
}

type Theme = ReturnType<typeof useTheme>;
const ThemeSwitch = ({ theme: [theme, set] }: { theme: Theme }) => (
  <div className="theme" role="group" aria-label="Colors">{THEMES.map(([k, icon, text]) => <button key={k} type="button" title={text} aria-label={text} aria-pressed={theme === k} onClick={() => set(k)}><Icon name={icon} /></button>)}</div>
);

function Side({ theme, status }: { theme: Theme; status: Status | null }) {
  const path = usePathname();
  const running = status?.running ? (status.mode === "live" ? "/live" : "/mock") : null;
  return (
    <aside className="side">
      <Link href="/" className="brand"><Logo /><span>Yaniv Trade</span></Link>
      <nav className="nav" aria-label="Screens">{NAV.map(([href, text, icon]) => (
        <Link key={href} href={href} aria-current={path.startsWith(href) ? "page" : undefined}><Icon name={icon} size={18} />{text === "Capabilities" ? <><span className="wide-only">{text}</span><span className="phone-only">Settings</span></> : <span>{text}</span>}{href === "/coach" && status?.coach_waiting && <i className="pulse" title="A suggestion waits for you" />}{href === running && <i className="pulse" title="Running now" />}</Link>
      ))}</nav>
      <ThemeSwitch theme={theme} />
    </aside>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const [auth, setAuth] = useState<"asking" | "in" | "out">("asking");
  const [hasPasskey, setHas] = useState(true);
  const [recovery, setRecovery] = useState(false);
  const [failing, setFailing] = useState(false);

  useEffect(() => {
    let over = false;
    const ask = async () => {
      try {
        const s = await api.get<{ login_needed: boolean; has_passkey: boolean; recovery?: boolean }>("/auth/status");
        if (over) return;
        setHas(s.has_passkey);
        setRecovery(!!s.recovery);
        setFailing(false);
        setAuth(!s.login_needed || getToken() ? "in" : "out");
      } catch {
        if (over) return;
        setFailing(true);
        setTimeout(ask, 2500);
      }
    };
    void ask();
    const other = (e: StorageEvent) => { if (e.key === KEY || e.key === null) void ask(); }; // signed in or out in another tab
    window.addEventListener("yaniv-auth", ask);
    window.addEventListener("storage", other);
    return () => { over = true; window.removeEventListener("yaniv-auth", ask); window.removeEventListener("storage", other); };
  }, []);

  if (auth === "asking") return <Waking failing={failing} />;
  if (auth === "out") return <Login first={!hasPasskey} recovery={recovery} />;
  return <Inside>{children}</Inside>;
}

function Inside({ children }: { children: ReactNode }) {
  const { data: status, error, reload } = useData<Status>("/status", 10_000);
  const live = useChannel("live");
  const [bar, setBar] = useState<TestBar | null>(null);
  const theme = useTheme();
  const onTest = usePathname().startsWith("/test/"); // the accent color of the whole screen follows the mode
  const ctx = useMemo(() => ({ status, reload }), [status, reload]);
  return (
    <StatusCtx.Provider value={ctx}><LiveCtx.Provider value={live}><BarCtx.Provider value={setBar}>
      <div className={`app ${onTest ? "in-test" : ""}`}><Side theme={theme} status={status} /><div className="page">
      <TopBar status={status} live={live} test={bar} reload={reload} />
      <main>
        {error && <Failed text={error} />}
        {status && !status.db_ok && <Notice kind="bad">The database does not answer. No new trades are opened until it is back. Open trades still close as planned, and {status.records_waiting} records are waiting to be saved.</Notice>}
        {status && status.mode === "live" && status.not_as_tested.length > 0 && <NotAsTested list={status.not_as_tested} />}
        {children}
        <footer className="foot"><span className="muted">Colors</span><ThemeSwitch theme={theme} /></footer>
      </main>
      </div></div>
    </BarCtx.Provider></LiveCtx.Provider></StatusCtx.Provider>
  );
}

const NotAsTested = ({ list }: { list: string[] }) => (
  <Notice kind="warn">Live trading uses a setup that was not tested: {list.slice(0, 4).join("; ")}{list.length > 4 && ` and ${list.length - 4} more`}. The results of the gates do not apply to it.</Notice>
);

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
  const [unsaved, setUnsaved] = useState(false);
  const { error, run, setError, busy } = useAction();
  const onTest = path.startsWith("/test/");
  const inTest = !!test?.running; // the main button then stops the test; otherwise it always stops the engine
  const real = status?.mode ?? "paper";
  const mode = onTest ? "test" : real;
  const engineKilled = live.view?.killed || status?.killed || false;
  const killed = inTest ? test.killed : engineKilled;
  const profit = onTest ? test?.profit ?? null : status || live.view ? (live.view ? live.view.pnl : status!.today?.net ?? 0) + (status?.plays_today ?? 0) : null;
  const stop = async () => { setUnsaved(!(await api.post<{ saved: boolean }>("/kill")).saved); await reload(); };
  const label = inTest ? "Kill switch, test" : onTest ? `Kill switch, ${real === "live" ? "LIVE" : "mock"}` : "Kill switch";
  return (
    <header className={`bar ${mode}`}>
      <div className="bar-in">
        {real === "live" && <Link href="/live" className="badge mode-live" title="The engine is trading with real money">{status?.running && <i className="pulse" aria-hidden />}LIVE</Link>}
        <Clock />
        <div className="bar-right">
          {profit !== null && <div className="profit" title={onTest ? "Pretend profit of this test, after costs" : "Profit after costs"}><span className="tiny">{onTest ? "This test" : `${real === "live" ? "Live" : "Mock"} today, after costs`}</span><b className={tone(profit)}>{signed(profit)}</b></div>}
          {killed
            ? <button className="btn outline-danger" disabled={busy} onClick={() => (inTest ? void run(test.rearm) : setAsking(true))}><Icon name="stop" />{onTest && !inTest ? `Stopped, ${modeName(real)}. Resume` : "Stopped. Resume"}</button>
            : <button className="btn danger" disabled={busy} title="Closes every position, cancels every order, and stays stopped" onClick={() => void run(inTest ? test.kill : stop)}><Icon name="stop" />{label}</button>}
          {inTest && real === "live" && status?.running && !engineKilled && <button className="btn danger" onClick={() => void run(stop)}><Icon name="stop" />Kill switch, LIVE</button>}
        </div>
      </div>
      {unsaved && engineKilled && !status?.db_ok && <div className="bar-in" style={{ paddingBottom: 10 }}><Notice kind="warn">Trading is stopped. The database does not answer, so this is not written down yet. The engine keeps trying; check here again if it restarts before then.</Notice></div>}
      {error && !asking && <div className="bar-in" style={{ paddingBottom: 10 }}><Notice kind="bad">{error} <button className="link" onClick={() => setError("")}>Dismiss</button></Notice></div>}
      {asking && (
        <TypeToConfirm title="Release the kill switch" phrase="RESUME" button="Resume trading" error={error} onClose={() => { setAsking(false); setError(""); }}
          onConfirm={(confirm) => run(async () => { await api.post("/rearm", { confirm }); await reload(); })}>
          <p>The engine may open new trades again right away, in {status?.mode === "live" ? "live mode with real money" : "mock mode"}.</p>
        </TypeToConfirm>
      )}
    </header>
  );
}
