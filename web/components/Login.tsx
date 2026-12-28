"use client";

import { useState } from "react";
import { setToken } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import { createPasskey, passkeyOptions, signIn } from "@/lib/passkey";
import { Failed } from "./ui";
import { Logo } from "./Logo";

export function Login({ first }: { first: boolean }) {
  const [code, setCode] = useState("");
  const { busy, error, run } = useAction();
  const enter = () => run(async () => setToken(await signIn()));
  const create = () => run(async () => setToken(await createPasskey(await passkeyOptions(code), code, "First passkey")));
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
      ) : <><p>Sign in with the passkey on this device or your phone.</p><button className="btn primary" disabled={busy} onClick={() => void enter()}>Sign in with passkey</button></>}
    </div></div>
  );
}
