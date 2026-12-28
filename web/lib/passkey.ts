import { startAuthentication, startRegistration, type PublicKeyCredentialCreationOptionsJSON, type PublicKeyCredentialRequestOptionsJSON } from "@simplewebauthn/browser";
import { api } from "./api";

/** Browsers explain a failed passkey in their own technical words. Say it plainly instead. */
async function plain<T>(ask: () => Promise<T>): Promise<T> {
  try {
    return await ask();
  } catch (e) {
    const name = e instanceof Error ? e.name : "";
    if (name === "InvalidStateError") throw new Error("This device already has a passkey for this app.");
    if (name === "NotSupportedError") throw new Error("This browser or device cannot use passkeys.");
    if (name === "SecurityError") throw new Error("Passkeys do not work at this web address. Open the app at its usual address.");
    throw new Error("No passkey was used. Try again, and choose the one you made for this app.");
  }
}

export async function signIn() {
  const optionsJSON = await api.post<PublicKeyCredentialRequestOptionsJSON>("/auth/login/options");
  const credential = await plain(() => startAuthentication({ optionsJSON }));
  return (await api.post<{ token: string }>("/auth/login", { credential })).token;
}

/** Ask for the passkey again before an important step. Null when the engine runs without sign-in. */
export async function checkPasskey() {
  const { login_needed } = await api.get<{ login_needed: boolean }>("/auth/status");
  if (!login_needed) return null;
  const optionsJSON = await api.post<PublicKeyCredentialRequestOptionsJSON>("/auth/check/options");
  return plain(() => startAuthentication({ optionsJSON }));
}

export const passkeyOptions = async (code: string) =>
  api.post<PublicKeyCredentialCreationOptionsJSON>("/auth/register/options", { code, passkey: code ? null : await checkPasskey() });

export async function createPasskey(optionsJSON: PublicKeyCredentialCreationOptionsJSON, code: string, name: string) {
  const credential = await plain(() => startRegistration({ optionsJSON }));
  return (await api.post<{ token: string }>("/auth/register", { credential, code, name })).token;
}
