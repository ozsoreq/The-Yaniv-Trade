"use client";

import { useEffect, useState } from "react";
import { ENGINE } from "@/lib/api";
import { Logo } from "./Logo";

const PATIENCE_S = 45;

/** While the engine does not answer. After a while it says what is wrong and what to do about it. */
export function Waking({ failing }: { failing: boolean }) {
  const [late, setLate] = useState(false);
  const [up, setUp] = useState<boolean | null>(null);
  useEffect(() => { const id = setTimeout(() => setLate(true), PATIENCE_S * 1000); return () => clearTimeout(id); }, []);
  useEffect(() => {
    if (!late) return;
    let over = false, id: ReturnType<typeof setTimeout>;
    const ask = async () => {
      const r = await fetch("/api/engine").then((x) => x.json() as Promise<{ up: boolean }>).catch(() => null);
      if (over) return;
      setUp(r ? r.up : null);
      id = setTimeout(ask, 10_000);
    };
    void ask();
    return () => { over = true; clearTimeout(id); };
  }, [late]);
  if (!late || up === null) return <div className="login"><div className="empty" role="status"><span className="waking"><Logo /></span><h1>Starting the engine</h1><p>{failing ? "It sleeps when there is nothing to do, and takes a few seconds to start." : "Connecting…"}</p></div></div>;
  return (
    <div className="login"><div className="panel" role="alert">
      <div className="login-brand"><Logo /><h1>{up ? "The engine refuses this web address" : "The engine does not answer"}</h1></div>
      {up ? <><p>The engine is running, but it only accepts the web address it was told about, and that is not this one.</p>
        <ol className="steps"><li>In Fly, open your app and then <b>Secrets</b> or its environment settings.</li><li>Set <b>UI_ORIGIN</b> to exactly <code>{window.location.origin}</code></li><li>Deploy the app again.</li></ol></>
        : <><p>It has been asked for {PATIENCE_S} seconds without an answer, so this is more than a short sleep.</p>
          <ol className="steps"><li>In Fly, open your app. If it says <b>Suspended</b> or <b>Stopped</b>, start its machine.</li><li>If it does not stay on, look at <b>Billing</b>. Without a card, Fly stops an app after five minutes.</li><li>If it keeps restarting, the reason is under <b>Logs &amp; Errors</b>.</li></ol></>}
      <p className="tiny">Engine address: {ENGINE}. This page keeps trying by itself.</p>
    </div></div>
  );
}
