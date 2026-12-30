/* Browser checks of the main flows.

   node tests/e2e.cjs http://localhost:3000

   Needs the web app and an engine with made-up prices (`yaniv demo`) and LOCAL_NO_LOGIN=1, and no test running.
   It changes saved settings and puts them back. Each line states the correct behaviour; Q numbers refer to the QA report. */
const { chromium } = require("playwright");

const web = (process.argv[2] || "http://localhost:3000").replace(/\/$/, "");
let failed = 0, passed = 0;

async function check(name, fn) {
  try {
    const r = await fn();
    if (r === false) throw new Error("not so");
    passed++;
    console.log("PASS", name);
  } catch (e) {
    failed++;
    console.log("FAIL", name, "-", String(e.message).split("\n")[0].slice(0, 200));
  }
}
const same = (a, b) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(`got ${JSON.stringify(a)}, expected ${JSON.stringify(b)}`); };

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 900 } });
  const page = await ctx.newPage();
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  const cap = (name) => page.locator(".cap", { has: page.locator("label", { hasText: new RegExp(`^${name}$`) }) }).first();
  const save = page.locator('.savebar button:text-is("Save")');
  const main = () => page.locator("main").innerText();
  /** Choose a day in the first or the last day's calendar. */
  const pick = async (p, n, day) => {
    await p.locator(".day-button").nth(n).click();
    for (let i = 0; i < 24 && !(await p.locator(`[data-day="${day}"]`).count()); i++) await p.click('[aria-label="Earlier month"]');
    await p.click(`[data-day="${day}"]`);
  };
  const start = async (day, speed) => {
    await page.goto(web + "/test");
    await page.waitForSelector("text=Start test");
    await pick(page, 0, day);
    await pick(page, 1, day);
    await page.locator(`button:text-is("${speed}")`).click();
    await page.click("text=Start test");
    await page.waitForURL(/test\/\w{12}$/);
  };

  // -- every screen --
  for (const [path, title] of [["/", "Test"], ["/mock", "Mock"], ["/live", "Live"], ["/capabilities", "Capabilities"], ["/stocks", "Stocks"], ["/stocks/NVDA", "NVDA, NVIDIA"], ["/results", "Results"], ["/test", "Test"], ["/coach", "Coach"], ["/control", "Mode and gates"]])
    await check(`${path} opens`, async () => { await page.goto(web + path); await page.waitForSelector(`h1:has-text("${title}")`); });
  await check("an unknown test explains itself", async () => { await page.goto(web + "/test/000000000000"); await page.waitForSelector(".notice, .empty"); });

  // -- a replay --
  const options = async () => (await (await Promise.all([page.waitForResponse((r) => r.url().endsWith("/tests/options") && r.request().method() === "GET"), page.goto(web + "/test")]))[0].json());
  const day = (await options()).days.at(-2);
  await check("a replay starts, pauses and holds still", async () => {
    await start(day, "60×");
    await page.waitForSelector(".tile");
    await page.click('button:has-text("Pause")');
    await page.waitForSelector('button:has-text("Continue")');
    await page.waitForTimeout(700);
    const t = () => page.locator("text=/of the day/").innerText();
    const a = await t();
    await page.waitForTimeout(1200);
    same(await t(), a);
  });
  await check("a second tab shows the same test and can continue it", async () => {
    const two = await ctx.newPage();
    await two.goto(page.url());
    await two.click('button:has-text("Continue")');
    await page.waitForSelector('button:has-text("Pause")');
    await two.close();
  });
  await check("reloading keeps the test on screen", async () => { await page.reload(); await page.waitForSelector(".tile"); });
  await check("ending a test shows its results", async () => { await page.click("text=End test and show results"); await page.waitForSelector("text=Copy settings to"); });

  let url;
  await check("a test at full speed finishes", async () => { await start(day, "Maximum"); url = page.url(); await page.waitForSelector("text=Copy settings to", { timeout: 30000 }); });
  await check("a finished test opens directly, and its trades add up to its result", async () => {
    await page.goto(url);
    await page.waitForSelector("text=Copy settings to");
    const head = await page.locator(".bar").innerText();
    const shown = Number(head.match(/This test\s+([+−-]?)\$([\d,.]+)/).slice(1).join("").replace("−", "-").replace(",", ""));
    const count = Number((await main()).match(/Trades \((\d+)\)/)[1]);
    if (!count) return same(shown, 0);
    await page.click("text=/^Trades \\(/");
    same(await page.locator("tbody tr").count(), count);
    const heads = await page.locator("thead th").allInnerTexts();
    const col = heads.findIndex((h) => /after costs/i.test(h));
    if (col < 0) throw new Error("no after-costs column in " + heads.join(", "));
    const nets = await page.locator(`tbody tr td:nth-child(${col + 1})`).allInnerTexts();
    const sum = nets.reduce((a, t) => a + Number(t.replace("−", "-").replace(/[$,+]/g, "")), 0);
    if (Math.abs(sum - shown) > 0.005 * count + 0.01) throw new Error(`rows add up to ${sum.toFixed(2)}, the bar shows ${shown}`);
  });
  await check("a day has 30 to 50 trades, and those made only for that are shown apart", async () => {
    await page.goto(url);
    await page.waitForSelector("text=Copy settings to");
    const n = Number((await main()).match(/Trades \((\d+)\)/)[1]);
    if (n < 30 || n > 50) throw new Error(`${n} trades`);
    await page.locator('.perf-side button:text-is("Why")').click();
    await page.waitForSelector("text=Filler trade");
  });
  await check("a what-if slider moves by keyboard and changes the bill", async () => {
    await page.click("text=Expenses");
    const panel = page.locator(".panel", { has: page.locator('h2:text-is("What if")') });
    await panel.waitFor();
    const before = await panel.innerText();
    await panel.locator("input[type=range]").nth(1).focus();
    for (let i = 0; i < 5; i++) await page.keyboard.press("ArrowRight");
    await page.waitForTimeout(1000);
    if ((await panel.innerText()) === before) throw new Error("nothing changed");
  });

  // -- capabilities --
  await check("trades a day are two numbers for all stocks together", async () => {
    await page.goto(web + "/capabilities");
    const c = cap("Trades a day");
    await c.waitFor();
    same([await c.getByLabel("Trades a day: At least").inputValue(), await c.getByLabel("Trades a day: At most").inputValue()], ["30", "50"]);
    same(await c.locator("text=Same for all stocks").count(), 0);
    await c.getByLabel("Trades a day: At least").fill("60");
    await save.click();
    await page.waitForSelector("text=/lower number cannot be above/");
    await page.click('.savebar button:has-text("Undo")');
  });
  await check("undo drops an edit", async () => {
    await page.goto(web + "/capabilities");
    await cap("Trailing stop").locator("label").first().click();
    await save.waitFor();
    await page.click('.savebar button:has-text("Undo")');
    await page.waitForFunction(() => !document.querySelector(".savebar"));
  });
  const breakout = async () => (await cap("Breakout setup").innerText()).match(/Different for [^.]*/)?.[0] ?? "none";
  await check("Q1 Breakout off and on again keeps each stock's own choice", async () => {
    await page.goto(web + "/capabilities");
    await cap("Breakout setup").waitFor();
    const before = await breakout();
    for (let i = 0; i < 2; i++) {
      await cap("Breakout setup").locator("input[type=checkbox]").first().click();
      await save.click();
      await page.waitForSelector("text=/Saved as version/");
      await page.reload();
      await cap("Breakout setup").waitFor();
    }
    same(await breakout(), before);
  });
  await check("Q7 leaving with unsaved changes asks first", async () => {
    await page.goto(web + "/capabilities");
    await cap("Trailing stop").locator("label").first().click();
    await save.waitFor();
    let asked = false;
    const yes = (d) => { asked = true; void d.dismiss(); };
    page.on("dialog", yes);
    await page.click(".nav >> text=Stocks");
    await page.waitForTimeout(700);
    page.off("dialog", yes);
    return asked || (await page.locator("dialog[open]").count()) > 0 || page.url().endsWith("/capabilities");
  });

  await check("Q7 unsaved changes are still there after leaving and coming back", async () => {
    await page.goto(web + "/stocks");
    await page.goto(web + "/capabilities");
    await save.waitFor();
    await page.click('.savebar button:has-text("Undo")');
    await page.reload();
    await cap("Trailing stop").waitFor();
    same(await page.locator(".savebar").count(), 0);
  });

  // -- calendar, change log, tests --
  await check("Q14 an event far ahead asks about the year, and is listed", async () => {
    await page.goto(web + "/stocks");
    const form = page.locator("form", { has: page.locator('button:text-is("Add event")') });
    await form.locator("select").first().selectOption("other");
    await form.locator("input[type=date]").fill(`${new Date().getFullYear() + 1}-12-15`);
    await form.locator("input[type=text]").fill("Far away");
    await form.locator("button").click();
    await page.click("dialog[open] >> text=Yes, add it");
    const row = page.locator("tr", { hasText: "Far away" });
    await row.waitFor();
    await row.locator("text=Remove").click();
    await row.waitFor({ state: "detached" });
  });
  await check("G1 the change log says what changed", async () => {
    await page.goto(web + "/control");
    const log = page.locator(".panel", { has: page.locator('h2:text-is("Change log")') });
    await log.locator("text=/Breakout setup, checkbox: (on → off|off → on)/").first().waitFor();
  });
  await check("only days with stored prices can be chosen", async () => {
    const { days } = await options();
    await page.click('.quick button:has-text("Last 2 weeks")');
    await page.waitForSelector("text=10 stored trading days chosen");
    await page.locator(".day-button").nth(0).click();
    const on = [];
    for (;;) {
      on.unshift(...(await page.locator(".days button:not(:disabled)").evaluateAll((x) => x.map((b) => b.dataset.day))));
      if (await page.locator('[aria-label="Earlier month"]').isDisabled()) break;
      await page.click('[aria-label="Earlier month"]');
    }
    same(on, days);
    if (!on.length || on.some((d) => [0, 6].includes(new Date(d).getUTCDay()))) throw new Error("a weekend can be chosen");
    await page.keyboard.press("Escape");
    await page.waitForSelector(".calendar", { state: "detached" });
    await pick(page, 0, on.at(-3)); // the last day may then not come before it
    await page.locator(".day-button").nth(1).click();
    if (on.at(-4).slice(0, 7) === on.at(-1).slice(0, 7) && !(await page.locator(`[data-day="${on.at(-4)}"]`).isDisabled())) throw new Error("a last day before the first");
    await page.keyboard.press("Escape");
  });
  await check("G2 the list of tests keeps the kill switch and the profit", async () => {
    await page.goto(web + "/test");
    await page.waitForSelector('.bar button:has-text("Kill switch")');
    await page.waitForSelector(".bar .profit");
  });
  await check("G3 a comparison shows how its setups differ, and a test can be deleted", async () => {
    await page.goto(web + "/test");
    await page.click("text=Compare two setups");
    await pick(page, 0, day);
    await pick(page, 1, day);
    await page.locator("text=Change checkboxes").nth(1).click();
    await page.locator("dialog[open] .cap", { hasText: "Trailing stop" }).first().locator("input[type=checkbox]").first().click();
    await page.click("dialog[open] >> text=Close");
    await page.click("text=Start test");
    await page.waitForSelector("text=How the setups differ", { timeout: 60000 });
    await page.waitForSelector("tr:has-text('Trailing stop')");
    await page.click("text=/^Checkboxes$/");
    await page.waitForSelector("text=What this test was allowed to do");
    if (await page.locator(".cap input:not(:disabled)").count()) throw new Error("the checkboxes of a finished test can be changed");
    const id = page.url().split("/").pop();
    await page.goto(web + "/test");
    const row = page.locator("tr", { has: page.locator(`a[href="/test/${id}"]`) });
    await row.locator("text=Delete").click();
    await page.locator("dialog[open] button:text-is('Delete')").click();
    await row.waitFor({ state: "detached" });
  });

  // -- kill switch --
  await check("the kill switch stays on across a reload and is released by typing", async () => {
    await page.goto(web + "/control");
    await page.click(".bar button.danger");
    const resume = page.locator('.bar button:has-text("Resume")');
    await resume.waitFor();
    await page.reload();
    await resume.click();
    await page.locator("dialog[open] input").fill("RESUME");
    await page.locator("dialog[open] button").last().click();
    await page.waitForSelector(".bar button.danger");
  });
  await check("Q10 the kill switch keeps a readable label under the pointer", async () => {
    await page.goto(web + "/control");
    await page.hover(".bar button.danger");
    await page.waitForTimeout(400);
    const c = await page.evaluate(() => {
      const s = getComputedStyle(document.querySelector(".bar button.danger"));
      const lum = (v) => v.match(/[\d.]+/g).slice(0, 3).map((x) => x / 255).map((x) => (x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4)).reduce((a, x, i) => a + x * [0.2126, 0.7152, 0.0722][i], 0);
      const [a, b] = [lum(s.color), lum(s.backgroundColor)].sort((x, y) => y - x);
      return (a + 0.05) / (b + 0.05);
    });
    if (c < 3) throw new Error(`contrast ${c.toFixed(2)}`);
  });
  await check("every price field on the control page has a name", async () => {
    await page.waitForSelector("text=Applies from");
    same(await page.evaluate(() => [...document.querySelectorAll("input")].filter((e) => e.getClientRects().length && !e.getAttribute("aria-label") && !e.getAttribute("aria-labelledby") && !e.title && ![...(e.labels ?? [])].some((l) => l.textContent.trim())).length), 0);
  });
  await check("Q16 a type-to-confirm box is ready for typing", async () => {
    await page.click(".bar button.danger");
    await page.click('.bar button:has-text("Resume")');
    await page.waitForSelector("dialog[open] input");
    const on = await page.evaluate(() => document.activeElement?.tagName);
    await page.locator("dialog[open] input").fill("RESUME");
    await page.locator("dialog[open] button").last().click();
    await page.waitForSelector(".bar button.danger");
    same(on, "INPUT");
  });

  // -- phone --
  const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  const small = await phone.newPage();
  await check("Coach: the news measurement is there and says that it changes nothing", async () => {
    await page.goto(`${web}/coach`);
    const p = page.locator("section", { has: page.getByRole("heading", { name: "Would news help?" }) });
    await p.waitFor();
    return /does not change any trade/.test(await p.innerText()) && /Company filings/.test(await p.innerText());
  });
  await check("Coach: the measurement of new ways is there and says that it changes nothing", async () => {
    await page.goto(`${web}/coach`);
    const p = page.locator("section", { has: page.getByRole("heading", { name: "Which small trades would pay for themselves?" }) });
    await p.waitFor();
    return /does not change any trade/.test(await p.innerText());
  });
  await check("Coach: the ten-year check is there and does not run with made-up prices", async () => {
    const p = page.locator("section", { has: page.getByRole("heading", { name: "Would holding strong stocks for weeks pay?" }) });
    await p.waitFor();
    return /does not change any trade/.test(await p.innerText()) && /needs real past prices/.test(await p.innerText());
  });
  await check("Coach: the results of both can be read, on a phone as well", async () => {
    const side = { year_pct: 13.4, worst_fall_pct: -22.3, halves: [5, 20], range: [10.9, 17.5], by_year: { 2017: 20.1, 2018: -4.5 }, traded_pct: 32, ahead_of_fund: -1.2, ahead_of_all: 2, worst_half: -3, score: 0.4, verdict: "no" };
    const rules = Object.fromEntries(["fund", "all", "best10", "best20", "learned"].map((k) => [k, { plain: side, brake: side }]));
    const good = { trades: 900, days: 400, a_day: 1.9, minutes: 60, gross_bps: 5.1, net_bps: 1.2, right: 0.51, score: 3.2, verdict: "pays" };
    const way = { net_bps: -3, right: 0.47, trades: 900, score: -2, over_any: 0, better: 0, sure: { trades: 0, net_bps: null }, verdict: "no" };
    const hold = { ways: { first: way, many: way, two: way }, any_bps: -4, moves_bps: 30, size_match: 0.3, way_match: 0 };
    const idle = { running: false, error: null, why: null, waits_for: { new_days: 0, needs_new: 5 }, stocks: 322, stored: 500, wanted: 500 };
    const answers = {
      slow: { ...idle, result: { from: "2017-01-04", to: "2026-12-29", learned_from: "2019-01-07", halves_at: "2021-12-30", stocks: 500, most_traded: 100, gone: 100, gone_found: 90, clear: 2, cost_bps: 5, needs_score: 2, flattered_pct: 21, rules, now: { picks: [{ symbol: "MU", rise_pct: 90 }], calm: true } } },
      wide: { ...idle, result: { stocks: 322, traded: 20, stored: 500, from: "2026-01-05", to: "2026-12-29", days: 240, needs_days: 40, needs_score: 3, picks: 2, cost_bps: 3, today: null, holds: { 30: hold, 60: hold, 120: hold, close: hold },
        micro: { days: 480, from: "2025-01-28", to: "2026-12-29", needs_score: 3, needs_days: 40, fund_cost_bps: 0.7, ways: { opening: good, patient: { trades: 0, days: 0, verdict: "early" } } } } },
    };
    for (const p of [page, small]) {
      for (const [k, v] of Object.entries(answers)) await p.route((u) => u.pathname.endsWith(`/${k}`), (r) => r.fulfill({ json: v }));
      await p.goto(`${web}/coach`);
      await p.getByText("1.2 points a year behind").first().waitFor();
      const text = await p.locator("main").innerText();
      if (!/Busy openings paid for itself/.test(text) || !/\+0\.01%/.test(text) || !/the rule would hold MU\. The brake is off/.test(text)) throw new Error("something is missing");
      if (await p.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw new Error("wider than the screen");
      await p.unrouteAll();
    }
  });
  await check("Stocks: all twenty are listed", async () => {
    await page.goto(`${web}/stocks`);
    await page.getByText("Exxon Mobil").waitFor();
    return (await page.locator("a.stock-link").count()) === 20 && /The 20 stocks/.test(await page.locator("main").innerText());
  });
  for (const path of ["/mock", "/live", "/capabilities", "/stocks", "/stocks/NVDA", "/results", "/test", "/coach", "/control", new URL(url || web).pathname])
    await check(`${path.startsWith("/stocks/") ? "Q15 " : ""}${path} fits a phone`, async () => {
      await small.goto(web + path);
      await small.waitForSelector("main h1");
      await small.waitForTimeout(500);
      same(await small.evaluate(() => Math.max(0, document.documentElement.scrollWidth - screen.width)), 0);
    });

  await check("Risk modes: the long list of settings only shows under Custom, and looking changes nothing", async () => {
    await page.goto(web + "/capabilities");
    const box = page.getByRole("checkbox", { name: /^Stop loss/ }).first();
    await box.waitFor();
    const version = await page.locator(".tag", { hasText: "Version" }).innerText();
    for (const name of ["Low risk", "High risk"]) {
      await page.locator(".mode-card", { hasText: name }).click();
      await box.waitFor({ state: "hidden" });
    }
    await page.locator(".mode-card", { hasText: "Custom" }).click();
    await box.waitFor();
    same(await page.locator(".tag", { hasText: "Version" }).innerText(), version);
  });
  await check("Risk modes: a test has the same three choices, and Custom still opens the checkboxes", async () => {
    await page.goto(web + "/test");
    const seg = page.getByRole("group", { name: "Settings for this test" }).or(page.getByRole("radiogroup", { name: "Settings for this test" }));
    await seg.getByText("High risk").click();
    await page.locator("text=Change checkboxes").waitFor({ state: "hidden" });
    await seg.getByText("Custom").click();
    await page.click("text=Change checkboxes");
    await page.locator("dialog[open] .cap").first().waitFor();
    await page.click("dialog[open] >> text=Close");
  });
  await check("no script errors on any screen", async () => same(errors, []));
  await browser.close();
  console.log(`${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
