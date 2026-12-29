// Called once a day by Vercel, about 1.5 to 2.5 hours before the New York open, and on Saturday for
// the weekly re-tuning. Any request starts the sleeping server; the engine then runs by itself.
// It only does what opening the app does, so it also works before a CRON_SECRET is set.
export const maxDuration = 60;

export async function GET(req: Request) {
  const secret = process.env.CRON_SECRET;
  if (secret && req.headers.get("authorization") !== `Bearer ${secret}`) return new Response("Not allowed", { status: 401 });
  const engine = process.env.NEXT_PUBLIC_ENGINE_URL?.replace(/\/+$/, "");
  if (!engine) return new Response("NEXT_PUBLIC_ENGINE_URL is not set", { status: 500 });
  for (let i = 0; i < 5; i++) {
    try {
      const r = await fetch(`${engine}/health`, { cache: "no-store", signal: AbortSignal.timeout(10_000) });
      if (r.ok) return Response.json({ awake: true });
    } catch { /* still starting */ }
    await new Promise((r) => setTimeout(r, 1500));
  }
  return new Response("The engine did not answer", { status: 502 });
}
