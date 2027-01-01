/* Browser checks of the ways of deciding in Mock: the model with its day and night strategy, chart reading, and the live model.

   python engine/tests/plays_server.py 8100 3100      the engine on a made-up market
   node tests/plays.cjs http://localhost:3100 http://localhost:8100

   Needs the web app built for that engine. It moves the engine's clock through three days of trading. */
const { chromium } = require("playwright");

const web = (process.argv[2] || "http://localhost:3000").replace(/\/$/, ""), engine = (process.argv[3] || "http://localhost:8000").replace(/\/$/, "");
let failed = 0, passed = 0;

async function check(name, fn) {
  try {
    if ((await fn()) === false) throw new Error("not so");
    passed++;
    console.log("PASS", name);
  } catch (e) {
    failed++;
    console.log("FAIL", name, "-", String(e.message).split("\n")[0].slice(0, 200));
  }
}

(async () => {
  const get = async (path) => (await fetch(engine + path)).json();
  /** Move the clock, and wait until the engine has done what belongs to that moment. */
  const to = async (day, clock, done) => {
    await get(`/_to?day=${day}&clock=${clock}`);
    for (let i = 0; i < 120; i++) { if (done(await get("/plays"))) return; await new Promise((r) => setTimeout(r, 500)); }
    throw new Error(`nothing happened on ${day} at ${clock}`);
  };
  for (let i = 0; i < 240; i++) { if (await get("/health").catch(() => null)) break; await new Promise((r) => setTimeout(r, 500)); } // the first start makes its market
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1360, height: 900 }, acceptDownloads: true })).newPage();
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  const card = (name) => page.locator(`section[aria-label="${name}"]`);
  const open = async (path) => { await page.goto(web + path); await page.waitForSelector("h1"); };
  const read = async (link) => { const [d] = await Promise.all([page.waitForEvent("download"), page.click(link)]); return require("fs").readFileSync(await d.path(), "utf8"); };

  await check("the day strategy watches its markets", async () => {
    await to("2026-12-14", "11:20", (p) => Object.keys(p.day.seen).length > 0);
    await open("/mock");
    await card("Day strategy").locator("text=Buys above").waitFor({ state: "attached" });
    await card("Night strategy").locator("text=Waits for the close").waitFor();
  });
  await check("the night strategy shows what it chose, and then holds", async () => {
    await to("2026-12-14", "15:46", (p) => p.night.picked);
    await open("/mock");
    await card("Night strategy").locator("text=Has chosen").waitFor();
    await to("2026-12-14", "16:02", (p) => p.night.holding);
    await open("/mock");
    await card("Night strategy").locator("text=/Holds \\d+ stocks/").waitFor();
    return (await card("Night strategy").locator(".names li").count()) === (await get("/plays")).night.holding.stocks.length;
  });
  await check("the numbers fill in after the morning", async () => {
    await to("2026-12-15", "09:35", (p) => !p.night.holding);
    await to("2026-12-15", "16:02", (p) => p.night.holding && p.day.over);
    await to("2026-12-16", "10:30", (p) => !p.night.holding && Object.keys(p.day.seen).length > 0);
    await open("/mock");
    const r = await get("/plays/results");
    await page.waitForSelector(`.figure:has-text("Finished trades") >> text="${r.both.count}"`);
    await page.click('button:text-is("Night strategy")');
    await page.waitForSelector(`.figure:has-text("Finished trades") >> text="${r.night.count}"`);
    await page.click('button:text-is("By day")');
    await page.click('button:text-is("Show as a table")');
    await page.waitForSelector("text=Index fund");
  });
  await check("every market has its own values, new every day", async () => {
    const own = (await get("/plays")).report.own, panel = card("Each stock’s own values");
    await panel.locator(`text=before ${own[0].before.usual.toFixed(2)}%`).first().waitFor();
    return own.length === (await get("/charts")).markets.length && new Set(own.map((x) => x.now.usual)).size === own.length;
  });
  await check("both strategies share the money", async () => {
    const { pot, night, day } = await get("/plays"), usd = (v) => v.toLocaleString("en-US", { style: "currency", currency: "USD" });
    if (Math.abs(pot.money - pot.began - night.made - day.made) > 0.011 || !night.made) return false;
    await card("Money").locator(`text=${usd(pot.money)} >> nth=0`).waitFor();
  });
  await check("the top bar shows what both made today", async () => {
    const s = await get("/status");
    return (await page.locator(".profit b").innerText()).replace(/[^\d.]/g, "") === Math.abs(s.plays_today).toFixed(2);
  });
  await check("the Mock log has every trade", async () => { const r = await get("/plays/results"); return ((await read('button:has-text("Download log")')).match(/^\w+,(long|short),/gm) || []).length === r.both.count; });
  await check("pretend money can be set, and the count starts again", async () => {
    await card("Money").locator("text=Set money").click();
    await page.fill('dialog input[type="number"]', "25000");
    await page.click("dialog button.primary");
    await card("Money").locator("text=$25,000.00 >> nth=0").waitFor();
    return (await get("/plays/results")).both.count === 0;
  });
  await check("the five-minute trades can be turned on and off", async () => {
    const flip = page.locator('section:has(h2:text-is("Five-minute trades of the older model")) .switch');
    await flip.click();
    await page.waitForSelector("text=its numbers are below");
    if (!(await get("/status")).five_minutes) return false;
    await flip.click();
    await page.waitForSelector("text=It is off, because");
    return !(await get("/status")).five_minutes;
  });
  await check("a test of all years", async () => {
    await open("/test");
    await page.click('button:text-is("All years")');
    await page.click('button:has-text("Run test")');
    await page.waitForSelector("text=S&P 500 index fund, bought once and kept", { state: "attached" });
    await page.click('button:text-is("By year")');
    await page.waitForSelector('.hbar-l:text-is("2019")');
    await page.click('button:text-is("Drop from peak")');
    await page.waitForSelector('svg[aria-label^="Distance from the highest point"]');
  });
  await check("a test of one month with doubled costs, and its log", async () => {
    await page.fill('input[type="date"] >> nth=0', "2026-05-01");
    await page.fill('input[type="date"] >> nth=1', "2026-05-31");
    await page.click('button:text-is("Doubled")');
    await page.click('button:has-text("Run test")');
    await page.waitForSelector("text=doubled costs");
    return /"costs": "doubled"/.test(await read('button:has-text("Download log")'));
  });
  const decide = (name) => card("Who decides").locator(`button:text-is("${name}")`).click();
  await check("chart reading on past days, beside the model", async () => {
    await decide("Chart reading");
    await page.click('button:text-is("All years")');
    await page.click('button:has-text("Run test")');
    await page.waitForSelector('td:text-is("Model, day and night")');
    await page.waitForSelector('td:text-is("Chart reading, day and night")');
    await page.click('button:text-is("What it saw")');
    const r = await get(`/charts/test?start=${await page.inputValue('input[type="date"] >> nth=0')}&end=${await page.inputValue('input[type="date"] >> nth=1')}&doubled=true`); // as chosen in the check before
    if (!r.night.count || r.night.count + r.charts.count !== r.both.count || Math.abs(r.night.net + r.charts.net - r.both.net) > 0.02) return false;
    for (const [part, key] of [["Night strategy", "night"], ["Chart reading by day", "charts"], ["Both together", "both"]]) {
      await page.click(`button:text-is("${part}")`);
      await page.waitForSelector(`.figure:has-text("Finished trades") >> text="${r[key].count.toLocaleString("en-US")}"`);
    }
    return /The chart reader follows/.test(await read('button:has-text("Download log")'));
  });
  await check("the live model on past days, beside the others", async () => {
    await decide("Live model");
    await page.click('button:text-is("All years")');
    await page.click('button:has-text("Run test")');
    for (const name of ["Model, day and night", "Chart reading, day and night", "Live model, day and night"]) await page.waitForSelector(`td:text-is("${name}")`);
    const r = await get(`/live-model/test?start=${await page.inputValue('input[type="date"] >> nth=0')}&end=${await page.inputValue('input[type="date"] >> nth=1')}&doubled=true`);
    if (!r.live.count || r.night.count + r.live.count !== r.both.count) return false;
    await page.click('button:text-is("Live model by day")');
    await page.waitForSelector(`.figure:has-text("Finished trades") >> text="${r.live.count.toLocaleString("en-US")}"`);
    return /The live model looks at/.test(await read('button:has-text("Download log")'));
  });
  await check("Mock can be switched to chart reading, on the same day", async () => {
    await to("2026-12-16", "15:00", (p) => p.on);
    for (let i = 0; i < 120 && (await get("/charts")).today !== "2026-12-16"; i++) await new Promise((r) => setTimeout(r, 500));
    await open("/mock");
    await decide("Chart reading");
    await page.waitForSelector('svg[aria-label^="QQQ today"]');
    await page.selectOption('section[aria-label="Chart"] select', "SPY");
    await page.waitForSelector('svg[aria-label^="SPY today"]');
    await card("Lean of the market").locator("text=/The market leans .* From 40% up it buys SPY, QQQ, SMH, XLK/").waitFor();
    if (!(await get("/charts")).night.made) return false;
    await card("Night strategy").locator("text=/Made so far/").waitFor();
    const s = await get("/status"), c = await get("/charts"), today = (await get("/charts/results?start=2026-12-16")).both.net + c.open.reduce((a, x) => a + x.pnl, 0);
    return (await get("/plays")).brain === "charts" && Math.abs(s.plays_today - today) < 0.011;
  });
  await check("the chart says what was read at any minute", async () => {
    await page.locator('svg[aria-label^="SPY today"]').scrollIntoViewIfNeeded();
    const box = await page.locator('svg[aria-label^="SPY today"]').boundingBox();
    await page.mouse.move(box.x + box.width / 3, box.y + 80);
    await page.locator(".tip", { hasText: "Balance point" }).waitFor();
    await page.mouse.move(0, 0);
  });
  await check("the live model says what it expects, and has money of its own", async () => {
    await decide("Live model");
    const panel = card("What the live model expects"), c = await get("/live-model");
    if (!c.looked || c.expects.length !== c.markets.length || c.began !== 10000) return false;
    await panel.locator("tbody tr").nth(c.expects.length - 1).waitFor();
    if (!(await panel.locator("tbody tr").first().innerText()).startsWith(c.expects[0].market)) return false;
    await card("Money").locator(`text=${c.money.toLocaleString("en-US", { style: "currency", currency: "USD" })} >> nth=0`).waitFor();
    if (c.open.length !== (await card("Open now").locator("tbody tr").count())) return false;
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/live.png`, fullPage: true });
    await page.waitForSelector('button:text-is("Live model by day")');
    const wide = async () => { await page.setViewportSize({ width: 360, height: 780 }); await page.waitForTimeout(500); const w = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth); await page.setViewportSize({ width: 1360, height: 900 }); return w; };
    if (await wide()) throw new Error("something hides to the side on a phone");
    const log = await read('button:has-text("Download log")'), brain = (await get("/plays")).brain;
    await decide("Chart reading");
    await card("Lean of the market").waitFor();
    return brain === "live" && /The live model looks at/.test(log);
  });
  await check("chart reading keeps its own numbers", async () => {
    await to("2026-12-16", "16:10", (p) => p.on);
    for (let i = 0; i < 120 && !(await get("/charts")).over; i++) await new Promise((r) => setTimeout(r, 500));
    const r = await get("/charts/results");
    await open("/mock");
    await page.waitForSelector(`.figure:has-text("Finished trades") >> text="${r.both.count}"`);
    return /The chart reader follows/.test(await read('button:has-text("Download log")'));
  });
  await check("at night the money of chart reading is in the stocks of the night strategy", async () => {
    let c;
    for (let i = 0; i < 120 && !(c = await get("/charts")).night.holding; i++) await new Promise((r) => setTimeout(r, 500));
    const held = c.night.holding.stocks.reduce((a, x) => a + x.qty * x.price, 0);
    if (Math.abs(held - c.overnight) > 0.011 || held > c.money) return false;
    await open("/mock");
    await card("Money").locator(`text=${c.overnight.toLocaleString("en-US", { style: "currency", currency: "USD" })}`).waitFor();
    await card("Night strategy").locator("text=/Holds \\d+ stocks/").waitFor();
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/charts-night.png`, fullPage: true });
    return (await card("Night strategy").locator(".names li").count()) === c.night.holding.stocks.length;
  });
  await check("every recorded day can be traced back to its trades", async () => {
    await open("/mock");
    const table = card("Records of every day"), r = await get("/mock/days");
    await table.locator("select").selectOption("charts");
    const d = r.days.find((x) => x.pot === "charts" && x.date === "2026-12-16");
    if (!d.night.trades || d.traded <= d.invested) return false;
    await table.locator('button:has-text("16 Dec 2026")').click();
    await table.locator(".inside tbody tr").nth(d.all.trades - 1).waitFor();
    await table.locator("text=What the engine said").waitFor();
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/records.png`, fullPage: true });
    if ((await table.locator(".inside tbody tr").count()) !== d.all.trades) return false;
    const cells = await table.locator("tr:has(button:has-text('16 Dec 2026')) > td").allInnerTexts(), plain = (v) => Number(v.replace("−", "-").replace(/[$,%+]/g, ""));
    if (d.nasdaq === null || plain(cells[1]) !== d.nasdaq || plain(cells[2]) !== Math.round(d.traded) || plain(cells[3]) !== d.balance || plain(cells[10]) !== Math.round(d.invested)) return false;
    await table.locator("select").selectOption("live");
    await table.locator('th:text-is("Live model by day")').waitFor();
    await table.locator("select").selectOption("all");
    await table.locator('th:text-is("Model")').waitFor();
    if (process.env.SHOTS) await table.screenshot({ path: `${process.env.SHOTS}/records-all.png` });
    await table.locator(`button[title="See every trade of Chart reading"]`).first().click();
    await table.locator(".inside").waitFor();
    const lines = (await read('button:has-text("Download for Excel")')).trim().split("\n");
    return lines.length - 1 === r.days.reduce((n, x) => n + x.all.trades, 0);
  });
  await check("nothing of the chart hides to the side on a phone", async () => {
    await page.setViewportSize({ width: 360, height: 780 });
    await page.waitForTimeout(500);
    const wide = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
    await page.setViewportSize({ width: 1360, height: 900 });
    return !wide;
  });
  await check("and back to the model", async () => { await decide("Model"); await card("Night strategy").waitFor(); return (await get("/plays")).brain === "model"; });
  await open("/test");
  await check("the older five-minute test is still there", async () => { await page.click('button:text-is("Five-minute trades")'); await page.waitForSelector("text=Start test"); });
  await check("the coach shows what was learned and tried", async () => { await open("/coach"); await page.waitForSelector("text=What it learned from the past"); await page.waitForSelector("text=How it improves itself"); });
  await check("the coach shows the ideas that are only watched", async () => { await page.goto(web + "/coach"); await card("Only watched, without money").locator("text=Betting against stocks").waitFor(); return true; });
  await check("Results shows both strategies", async () => { await open("/results"); await page.waitForSelector('button:text-is("Day strategy")'); });
  await check("nothing hides to the side on a phone", async () => {
    await page.setViewportSize({ width: 360, height: 780 });
    for (const path of ["/mock", "/test", "/coach", "/results", "/capabilities"]) { await open(path); await page.waitForTimeout(700); if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw new Error(path); }
  });
  await check("no errors in the browser", async () => { if (errors.length) throw new Error(errors[0]); });
  console.log(`${passed} passed, ${failed} failed`);
  await browser.close();
  process.exit(failed ? 1 : 0);
})();
