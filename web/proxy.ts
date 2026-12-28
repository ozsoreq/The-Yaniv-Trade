import { NextResponse, type NextRequest } from "next/server";

const engine = (process.env.NEXT_PUBLIC_ENGINE_URL ?? "http://localhost:8000").replace(/\/+$/, "");
const socket = engine.replace(/^http/, "ws");
const dev = process.env.NODE_ENV !== "production";

/** Only scripts that carry this page's own random number may run, so text that slips into a page can never act as code. */
export function proxy(req: NextRequest) {
  const nonce = btoa(crypto.randomUUID());
  const csp = [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'", // charts and rows set sizes in style attributes, which cannot carry a number
    "img-src 'self' data: blob:",
    "font-src 'self'",
    `connect-src 'self' ${engine} ${socket}${dev ? " ws:" : ""}`,
    "object-src 'none'",
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "form-action 'self'",
  ].join("; ");
  const headers = new Headers(req.headers);
  headers.set("content-security-policy", csp); // Next.js reads the number from here
  const res = NextResponse.next({ request: { headers } });
  res.headers.set("content-security-policy", csp);
  return res;
}

export const config = { matcher: ["/((?!api/|_next/static|_next/image|icon.svg).*)"] };
