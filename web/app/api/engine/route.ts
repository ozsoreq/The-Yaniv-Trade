// Asks the engine from here, not from the browser. When this works and the browser's own request does not,
// the engine is running but does not accept this web address.
export async function GET() {
  const engine = process.env.NEXT_PUBLIC_ENGINE_URL?.replace(/\/+$/, "") ?? "";
  let up = false;
  try {
    up = (await fetch(`${engine}/health`, { cache: "no-store", signal: AbortSignal.timeout(20_000) })).ok;
  } catch { /* no answer */ }
  return Response.json({ engine, up }, { headers: { "cache-control": "no-store" } });
}
