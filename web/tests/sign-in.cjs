/* Browser checks of passkeys, with pretend devices.

   node tests/sign-in.cjs http://localhost:3000 <setup code>

   Needs the web app and an engine on an empty or made-up data folder, with SETUP_CODE set, without LOCAL_NO_LOGIN, and no passkey yet. */
const { chromium } = require("playwright");

const [web, code] = [(process.argv[2] || "http://localhost:3000").replace(/\/$/, ""), process.argv[3] || ""];
let failed = 0;
async function check(name, fn) {
  try { await fn(); console.log("PASS", name); }
  catch (e) { failed++; console.log("FAIL", name, "-", String(e.message).split("\n")[0].slice(0, 200)); }
}
const device = (transport) => ({ options: { protocol: "ctap2", transport, hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 900 } });
  const page = await ctx.newPage();
  page.setDefaultTimeout(8000);
  const cdp = await ctx.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  const first = (await cdp.send("WebAuthn.addVirtualAuthenticator", device("internal"))).authenticatorId;
  const signedIn = (p) => p.waitForSelector("nav.nav");
  const signedOut = (p) => p.waitForSelector(".login .panel");
  const account = page.locator(".panel", { has: page.locator('h2:text-is("Sign-in")') });

  await check("the first passkey needs the setup code", async () => {
    await page.goto(web);
    await page.fill("input[type=password]", "wrong-code-wrong-code");
    await page.click("text=Create passkey");
    await page.waitForSelector(".login .notice.bad");
    await page.fill("input[type=password]", code);
    await page.click("text=Create passkey");
    await signedIn(page);
  });
  await check("signing out in one tab signs out the other", async () => {
    const two = await ctx.newPage();
    await two.goto(web);
    await signedIn(two);
    await page.goto(web + "/control");
    await account.locator('button:text-is("Sign out")').click();
    await signedOut(page);
    await signedOut(two);
    await two.close();
  });
  await check("a refused passkey is explained in plain words", async () => {
    await cdp.send("WebAuthn.setUserVerified", { authenticatorId: first, isUserVerified: false });
    await page.click("text=Sign in with passkey");
    const text = await page.locator(".login .notice.bad").innerText();
    await cdp.send("WebAuthn.setUserVerified", { authenticatorId: first, isUserVerified: true });
    if (!/No passkey was used/.test(text)) throw new Error(text);
  });
  await check("signing in with the passkey", async () => { await page.click("text=Sign in with passkey"); await signedIn(page); });
  await check("a second passkey is added after a fresh check", async () => {
    await account.locator("text=Add another passkey").click();
    const create = account.locator("button", { hasText: "Create the new passkey" });
    await create.waitFor();
    await cdp.send("WebAuthn.setAutomaticPresenceSimulation", { authenticatorId: first, enabled: false });
    await cdp.send("WebAuthn.addVirtualAuthenticator", device("usb"));
    await create.click();
    await page.waitForFunction(() => [...document.querySelectorAll("tbody tr")].filter((r) => /Remove/.test(r.innerText) && /passkey|Added/.test(r.innerText)).length === 2);
    await cdp.send("WebAuthn.setAutomaticPresenceSimulation", { authenticatorId: first, enabled: true });
  });
  await check("removing a passkey keeps this tab signed in, and the last one stays", async () => {
    await account.locator("tr", { hasText: "First passkey" }).locator("text=Remove").click();
    await page.click("text=Remove with my passkey");
    await account.locator("text=Removed").waitFor();
    await page.waitForTimeout(3000);
    await signedIn(page);
    if (await account.locator("tbody >> text=Remove").count()) throw new Error("the last passkey can be removed");
  });
  await check("signing out on every device ends this session too", async () => {
    await account.locator("text=Sign out on every device").click();
    await signedOut(page);
  });
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
