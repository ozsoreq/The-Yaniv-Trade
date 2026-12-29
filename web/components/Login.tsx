"use client";

import { useState } from "react";
import { setToken } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import { createPasskey, passkeyOptions, signIn } from "@/lib/passkey";
import { Failed } from "./ui";
import { Logo } from "./Logo";

export function Login({ first, recovery }: { first: boolean; recovery: boolean }) {
  const [code, setCode] = useState("");
  const [lost, setLost] = useState(false);
  const { busy, error, run } = useAction();
  const enter = () => run(async () => setToken(await signIn()));
  const create = () => run(async () => setToken(await createPasskey(await passkeyOptions(code), code, first ? "First passkey" : "Added with the recovery code")));
  return (
    <div className="login"><div className="panel">
      <div className="login-brand"><Logo /><h1>Yaniv Trade</h1></div>
      <Failed text={error} />
      {first ? (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void create(); }}>
          <p>Create the passkey that will open this app. You need the setup code you gave the engine as SETUP_CODE.</p>
          <label className="field"><span>Setup code</span><input type="password" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="off" required /></label>
          <button className="btn primary" disabled={busy || !code}>Create passkey</button>
        </form>
      ) : <><p>Sign in with the passkey on this device or your phone.</p><button className="btn primary" disabled={busy} onClick={() => void enter()}>Sign in with passkey</button>
        <button className="link small" aria-expanded={lost} onClick={() => setLost(!lost)}>I lost my passkey</button>
        {lost && (recovery ? <form className="stack" onSubmit={(e) => { e.preventDefault(); void create(); }}>
          <p>Type the RECOVERY_CODE that you set in Fly. It creates one new passkey, and signs out every other device.</p>
          <label className="field"><span>Recovery code</span><input type="password" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="off" required /></label>
          <button className="btn primary" disabled={busy || !code}>Create a new passkey</button></form>
          : <div className="stack"><p>You can let yourself back in from Fly, because only you can open it:</p>
            <ol className="steps"><li>In Fly, open your app, then <b>Secrets</b>.</li><li>Add <b>RECOVERY_CODE</b> with a new, long text of 16 characters or more. Do not reuse an old one.</li><li>Deploy, then come back to this page.</li></ol></div>)}</>}
    </div></div>
  );
}
