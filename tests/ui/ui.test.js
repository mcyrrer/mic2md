// Browser test of the web UI against fake_server.py:  node tests/ui/ui.test.js [name filter]
// Needs Playwright with Chromium. SHOTS=<folder> also saves screenshots there.
"use strict";
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const path = require("node:path");
const { chromium } = require("playwright");

const BUDGET = "2026-12-17T09-00-00-budgetavstamning-q1";

let base;
let browser;
const tests = [];
const test = (name, fn, options = {}) => tests.push({ name, fn, options });

const cmd = async (name, data = {}) =>
  (await fetch(`${base}/__test/${name}`, { method: "POST", body: JSON.stringify(data) })).json();
const emit = (name, data) => cmd("emit", { name, data });
const calls = async (method, url) => (await cmd("requests")).filter((r) => r.method === method && r.path === url);

/** Wait until `fn` stops throwing. */
async function eventually(fn, ms = 4000) {
  const end = Date.now() + ms;
  for (;;) {
    try {
      return await fn();
    } catch (error) {
      if (Date.now() > end) throw error;
      await new Promise((r) => setTimeout(r, 40));
    }
  }
}
const see = (page, selector, text) => eventually(async () => {
  const found = (await page.locator(selector).allInnerTexts()).join("\n");
  assert.ok(text instanceof RegExp ? text.test(found) : found.includes(text), `${selector}: ${JSON.stringify(found)} lacks ${text}`);
});
const focused = (page) => page.evaluate(() => document.activeElement.id || document.activeElement.tagName);
const open = async (page, hash = "") => {
  await page.goto(`${base}/${hash}`);
  await page.waitForSelector("h1");
};
const shot = async (page, name) => {
  if (!process.env.SHOTS) return;
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: path.join(process.env.SHOTS, `${name}.png`), fullPage: true });
};

// ---------------------------------------------------------------- overview

test("overview lists sessions, with a neutral title for sensitive ones", async (page) => {
  await open(page);
  await see(page, ".line", "Releaseplanering 2.4");
  await see(page, ".line", "Enskilt samtal");
  await see(page, ".line", "42 min");
  await see(page, ".line", "1 tim 2 min");
  await see(page, "main", "2 öppna åtgärder");
  await see(page, "#mode", "Allt stannar på datorn");
  assert.ok(!(await page.innerText("main")).includes("Lönesamtal"));
  assert.equal(await focused(page), "BODY");
  await shot(page, "overview-light");
});

test("a failed run can be retried", async (page) => {
  await open(page);
  const row = page.locator(`[data-id="${BUDGET}"]`);
  await see(page, `[data-id="${BUDGET}"]`, "Putsningen misslyckades");
  await row.locator("button").click();
  await see(page, `[data-id="${BUDGET}"]`, "Bearbetar texten");
  const [call] = await calls("POST", `/api/sessions/${BUDGET}/process`);
  assert.deepEqual(call.body, { steps: ["polish", "tags", "summary"], allow_cloud: false });
  await eventually(async () => assert.equal(await cmd("jobs"), 1));
  await cmd("job", { status: "done" });
  await eventually(async () => assert.ok(!(await row.innerText()).includes("misslyckades")));
  assert.equal(await row.locator("button").count(), 0);
});

for (const status of [404, 501]) {
  test(`retry says so when the call does not exist (${status})`, async (page) => {
    await cmd("fail", { [`POST /api/sessions/${BUDGET}/process`]: { status } });
    await open(page);
    await page.click(`[data-id="${BUDGET}"] button`);
    await see(page, `[data-id="${BUDGET}"]`, "Det går inte att köra om härifrån än");
    assert.equal(await focused(page), `retry-${BUDGET}`);
  }, { noise: [String(status)] });
}

test("empty, loading, error and signed-out states", async (page) => {
  await cmd("set", { sessions: [] });
  await cmd("fail", { "GET /api/sessions": { delay: 0.3 } });
  await open(page);
  await see(page, "main", "Laddar");
  await see(page, "main", "Inga inspelningar än");
  await cmd("fail", { "GET /api/sessions": { status: 500, code: "internal", message: "Disken är full" } });
  await page.reload();
  await see(page, "main", "Disken är full");
  await cmd("fail", {});
  await cmd("set", { signed_in: false });
  await page.click("#reload");
  await see(page, "main", "Öppna sidan från terminalen med mic2md web");
  await cmd("set", { signed_in: true });
  await page.click("main button");
  await see(page, "h1", "Översikt");
}, { noise: ["500", "401"] });

test("type and tag filters", async (page) => {
  await open(page);
  await page.focus("#filter-type");
  await page.selectOption("#filter-type", "thoughts");
  await eventually(async () => assert.equal(await page.locator(".line li").count(), 1));
  assert.equal(await focused(page), "filter-type");
  await page.goto(`${base}/#oversikt?tag=budget`);
  await see(page, ".filters", "Tagg: budget");
  await eventually(async () => assert.equal(await page.locator(".line li").count(), 1));
  await page.click("text=Ta bort filtret");
  await eventually(async () => assert.equal(await page.locator(".line li").count(), 5));
});

test("language and cloud sign", async (page) => {
  await cmd("set", { status: { cloud: true, backend: "claude", model: "sonnet", llm_ok: false, llm_message: "claude not found" } });
  await open(page);
  await see(page, "#mode.cloud", "Claude (moln), sonnet");
  await see(page, "#mode.cloud", "claude not found");
  await page.click("#lang");
  await see(page, "h1", "Overview");
  assert.equal(await page.getAttribute("html", "lang"), "en");
  assert.equal(await focused(page), "lang");
  await page.reload();
  await see(page, "h1", "Overview");
  const [sv, en, missing] = await page.evaluate(async () => {
    const { STRINGS } = await import("/js/i18n.js");
    const holes = (s) => (s.match(/\{\w+\}/g) ?? []).sort().join();
    return [Object.keys(STRINGS.sv), Object.keys(STRINGS.en), Object.keys(STRINGS.sv).filter((k) => holes(STRINGS.sv[k]) !== holes(STRINGS.en[k] ?? ""))];
  });
  assert.deepEqual(sv, en);
  assert.deepEqual(missing, []);
});

test("English is used for other browser languages, and unknown pages say so", async (page) => {
  await open(page, "#finns-inte");
  await see(page, "h1", "This page does not exist");
  await open(page, "#mote-%E0%A4%A");
  await see(page, "h1", "This page does not exist");
}, { locale: "de-DE" });

// ---------------------------------------------------------------- runner

async function main() {
  const server = spawn("python3", [path.join(__dirname, "fake_server.py")], { stdio: ["ignore", "pipe", "inherit"] });
  let failed = 0;
  try {
    const [line] = await once(server.stdout, "data");
    base = String(line).trim();
    browser = await chromium.launch();
    for (const { name, fn, options } of tests) {
      if (process.argv[2] && !name.includes(process.argv[2])) continue;
      await cmd("reset");
      const { noise = [], ...rest } = options;
      const context = await browser.newContext({ locale: "sv-SE", viewport: { width: 1280, height: 900 }, colorScheme: "light", ...rest });
      const page = await context.newPage();
      page.setDefaultTimeout(5000);
      const problems = [];
      page.on("pageerror", (error) => problems.push(`page error: ${error.stack}`));
      page.on("console", (message) => {
        // Blocked by the CSP, failed loads and so on. Expected answers are listed in `noise`.
        if (message.type() === "error" && !noise.some((n) => message.text().includes(n))) problems.push(message.text());
      });
      page.on("request", (request) => {
        if (!request.url().startsWith(base) && !request.url().startsWith("data:")) problems.push(`outside request: ${request.url()}`);
      });
      const began = Date.now();
      try {
        await fn(page);
        assert.deepEqual(problems, []);
        console.log(`ok    ${name} (${Date.now() - began} ms)`);
      } catch (error) {
        failed++;
        console.log(`FAIL  ${name}\n${error.stack}\n${problems.join("\n")}`);
      }
      await context.close();
    }
  } finally {
    await browser?.close();
    server.kill();
  }
  console.log(failed ? `${failed} failed` : "all passed");
  process.exitCode = failed ? 1 : 0;
}

main();
