"use client";

import { startAuthentication, startRegistration, type PublicKeyCredentialCreationOptionsJSON, type PublicKeyCredentialRequestOptionsJSON } from "@simplewebauthn/browser";
import { useState } from "react";
import { api, setToken } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import { Failed } from "./ui";

export async function addPasskey(code: string, name: string) {
  const optionsJSON = await api.post<PublicKeyCredentialCreationOptionsJSON>("/auth/register/options", { code });
  const credential = await startRegistration({ optionsJSON });
  return (await api.post<{ token: string }>("/auth/register", { credential, code, name })).token;
}

export function Login({ first }: { first: boolean }) {
  const [code, setCode] = useState("");
  const { busy, error, run } = useAction();
  const signIn = () => run(async () => {
    const optionsJSON = await api.post<PublicKeyCredentialRequestOptionsJSON>("/auth/login/options");
    const credential = await startAuthentication({ optionsJSON });
    setToken((await api.post<{ token: string }>("/auth/login", { credential })).token);
  });
  const create = () => run(async () => setToken(await addPasskey(code, "First passkey")));
  return (
    <div className="login"><div className="panel">
      <h1>Yaniv Trade</h1>
      <Failed text={error} />
      {first ? (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void create(); }}>
          <p>Create the passkey that will open this app. You need the setup code you gave the engine as SETUP_CODE.</p>
          <label className="field"><span>Setup code</span><input type="password" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="off" required /></label>
          <button className="btn primary" disabled={busy || !code}>Create passkey</button>
        </form>
      ) : <><p>Sign in with the passkey on this device or your phone.</p><button className="btn primary" disabled={busy} onClick={() => void signIn()}>Sign in with passkey</button></>}
    </div></div>
  );
}
