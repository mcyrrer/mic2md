// Browser test of the web UI against fake_server.py:  node tests/ui/ui.test.js [name filter]
// Needs Playwright with Chromium. SHOTS=<folder> also saves screenshots there.
"use strict";
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const path = require("node:path");
const { chromium } = require("playwright");
const CASES = require("./normalize_cases.json");

const RELEASE = "2026-12-22T10-00-00-releaseplanering-2-4";
const BUDGET = "2026-12-17T09-00-00-budgetavstamning-q1";
const SECRET = "2026-12-18T13-00-00";
const HOSTILE = "2026-12-16T09-00-00-hostile";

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
const options = (page) => page.locator("[role=option]:visible span").allInnerTexts();
const chips = (page) => page.locator(".chips li").evaluateAll((els) => els.map((el) => el.firstChild.data));
const open = async (page, hash = "") => {
  await page.goto(`${base}/${hash}`);
  await page.waitForSelector("h1");
};
const shot = async (page, name) => {
  if (!process.env.SHOTS) return;
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: path.join(process.env.SHOTS, `${name}.png`), fullPage: true });
};
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const refocus = (page) => page.evaluate(() => dispatchEvent(new Event("focus")));
const sentNotes = async () => (await calls("POST", "/api/recordings/current/notes")).map((r) => r.body.text);
const llmShown = async () => {
  const { backend, model, llm_url } = await (await fetch(`${base}/api/status`)).json();
  return { backend, model, llm_url };
};
const CLOUD = { status: { cloud: true, backend: "claude", model: "sonnet" } };
async function startRecording(page, title = "Provmöte") {
  await open(page, "#spela-in");
  await page.fill("#f-title", title);
  await page.click("#start");
  await page.waitForSelector("#stage");
  await eventually(async () => assert.equal(await cmd("streams"), 1));
}

// ---------------------------------------------------------------- overview

test("overview lists sessions, with a neutral title for sensitive ones", async (page) => {
  await open(page);
  await see(page, ".line", "Releaseplanering 2.4");
  await see(page, ".line", "Enskilt samtal");
  await see(page, ".line", "42 min");
  await see(page, ".line", "1 tim 2 min");
  await see(page, "#open-actions", "4 öppna åtgärder");
  await see(page, "main", "Rätta inloggningsfelet");
  await see(page, "main", "1 åtgärd. Texten visas bara i inspelningen.");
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
  assert.deepEqual(call.body, { steps: ["polish", "tags", "actions", "summary"], allow_cloud: false, cloud_shown: false, llm_shown: await llmShown() });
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
  await cmd("fail", { "GET /api/sessions": { status: 500, code: "disk_full", message: "Disken är full" } });
  await page.reload();
  await see(page, "main", "Disken är full");
  await cmd("fail", {});
  await cmd("set", { signed_in: false });
  await page.click("#reload");
  await see(page, "main", "Kör mic2md web i terminalen igen");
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

// ---------------------------------------------------------------- recording

test("tag normalization is the same as in Python", async (page) => {
  await open(page);
  const got = await page.evaluate(async (texts) => {
    const { normalizeTag } = await import("/js/tags.js");
    return texts.map((text) => [text, normalizeTag(text)]);
  }, Object.keys(CASES));
  assert.deepEqual(Object.fromEntries(got), CASES);
});

test("tag picker with the keyboard", async (page) => {
  await open(page, "#spela-in");
  const input = page.locator("[role=combobox]");
  await input.click();
  await eventually(async () => assert.deepEqual((await options(page))[0], "budget"));
  await see(page, "[role=option]", "9 inspelningar");
  await shot(page, "tags-light");
  await input.pressSequentially("do");
  await eventually(async () => assert.deepEqual(await options(page), ["dokumentation", "Skapa ”do”"]));
  await input.press("ArrowDown");
  assert.equal(await input.getAttribute("aria-activedescendant"), await page.locator("[aria-selected=true]").getAttribute("id"));
  await input.press("Tab");
  assert.deepEqual(await chips(page), ["dokumentation"]);
  await input.pressSequentially("Q4 Budget,");
  assert.deepEqual(await chips(page), ["dokumentation", "q4-budget"]);
  await input.press("Escape");
  assert.equal(await page.locator("[role=listbox]").isVisible(), false);
  assert.equal(await input.getAttribute("aria-expanded"), "false");
  await input.press("ArrowDown");
  await eventually(async () => assert.ok((await options(page)).includes("budget")));
  await input.press("ArrowUp"); // from nothing to the last one
  await input.press("Enter");
  assert.equal((await chips(page)).length, 3);
  await input.press("Backspace");
  assert.deepEqual(await chips(page), ["dokumentation", "q4-budget"]);
  await input.pressSequentially("Dokumentation");
  await input.press("Enter"); // already there
  assert.deepEqual(await chips(page), ["dokumentation", "q4-budget"]);
  assert.equal(await input.inputValue(), "");
  await input.fill("a,b,c,d,e,f,g,h");
  assert.deepEqual((await chips(page)).length, 8);
  assert.equal(await input.inputValue(), "g,h");
  await see(page, ".pick", "Högst åtta taggar");
  assert.equal((await options(page)).length, 0);
  await page.click("[aria-label='Ta bort taggen a']");
  assert.equal((await chips(page)).length, 7);
  assert.equal((await calls("POST", "/api/recordings")).length, 0);
});

test("tag suggestions: clicking works and stale answers are ignored", async (page) => {
  await cmd("fail", { "GET /api/tags": { delay: 0.5, q: "b" } });
  await open(page, "#spela-in");
  const input = page.locator("[role=combobox]");
  await input.click();
  await input.fill("b");
  await page.waitForTimeout(200); // past the pause, so the slow question is sent
  await input.fill("inl");
  await eventually(async () => assert.deepEqual(await options(page), ["inloggning", "Skapa ”inl”"]));
  await page.waitForTimeout(500);
  assert.deepEqual(await options(page), ["inloggning", "Skapa ”inl”"]);
  await page.locator("[role=option]").first().click();
  assert.deepEqual(await chips(page), ["inloggning"]);
  assert.equal(await focused(page), await input.getAttribute("id"));
  await input.pressSequentially("budget", { delay: 10 });
  await page.waitForTimeout(250);
  const asked = (await calls("GET", "/api/tags")).map((r) => r.query.q).filter(Boolean);
  assert.deepEqual(asked, ["b", "inl", "budget"]);
});

test("record, take notes, stop and land on the session", async (page) => {
  await open(page, "#spela-in");
  await eventually(async () => assert.equal(await page.inputValue("#f-title"), "Planering av release 2.4"));
  await see(page, "#title-help", "Hämtad från kalendern");
  await page.selectOption("#f-mic", { label: "USB-mikrofon" });
  await page.fill("[role=combobox]", "kund");
  await shot(page, "form-light");
  await page.click("#start"); // also adds the tag that was typed
  await page.waitForSelector("#stage");
  const [call] = await calls("POST", "/api/recordings");
  assert.deepEqual(call.body, {
    title: "Planering av release 2.4", participants: ["Anna Berg", "Lund, Erik"], type: "meeting", language: "sv",
    device: "3:USB-mikrofon", tags: ["kund"], sensitive: false, allow_cloud: false, use_llm: true, cloud_shown: false, llm_shown: await llmShown(),
  });
  await see(page, "#recbtn", "Inspelning pågår");
  await eventually(async () => assert.equal(await cmd("streams"), 1));

  await page.click("#note");
  await page.keyboard.type("Kolla ");
  await emit("partial", { text: "Då kan vi" });
  await see(page, "#partial", "Då kan vi…");
  await emit("line", { id: 1, at: 4, text: "Då kan vi börja, sa Erik.", uncertain: ["erik"] });
  await see(page, "#live", "Då kan vi börja, sa Erik");
  assert.equal(await page.locator("#live .unsure").evaluate((el) => el.firstChild.data), "Erik");
  await see(page, "#partial", "Lyssnar");
  await emit("level", { level: 0.1, speaking: true });
  await eventually(async () => assert.match(await page.locator("#bars i").last().getAttribute("style"), /height: 68\.6\d*%/));
  await page.keyboard.type("budgeten"); // the field was not redrawn in between
  assert.equal(await page.inputValue("#note"), "Kolla budgeten");
  await page.keyboard.press("Enter");
  await see(page, "#notes", "Kolla budgeten");
  await eventually(async () => assert.equal(await page.inputValue("#note"), ""));
  assert.equal(await page.locator("#notes .tr").count(), 1);
  await shot(page, "live-light");

  await page.fill("#note", "halvskriven");
  await page.click("#stop");
  await see(page, "h1", "Sparar inspelningen");
  assert.deepEqual((await calls("POST", "/api/recordings/current/notes")).map((r) => r.body.text), ["Kolla budgeten", "halvskriven"]);
  await see(page, "#view", "De sista orden transkriberas");
  assert.equal(await page.locator(".steps").count(), 0);
  await shot(page, "finishing-light");
  const { session_id: id } = await (await fetch(`${base}/api/recordings/current`)).json();
  await cmd("finish");
  await eventually(() => assert.ok(page.url().includes(`#mote-${id}`)));
  await eventually(async () => assert.equal(await cmd("streams"), 0));
  await see(page, "#toast", "Inspelningen är sparad");
  assert.equal(await page.locator("#toast a").count(), 0); // it is this page
  // The session's page shows the steps, while the next recording can start.
  await cmd("job", { step: { name: "polish", status: "running", chars: 1234 } });
  await see(page, "#job .running", /Putsar texten[^]*1\s234 tecken/);
  await see(page, "#view", "Originaltexten är redan sparad");
  await see(page, ".panel", "Då kan vi börja, sa Erik");
  await see(page, "#work", "Bearbetar texten");
  assert.equal(await page.innerText("#recbtn"), "Spela in");
  await shot(page, "job-light");
  await cmd("job", { status: "done" });
  await see(page, ".panel", "Budgeten ligger något över plan");
  assert.equal(await page.locator("#job").count(), 0);
  await eventually(async () => assert.equal(await page.isVisible("#work"), false));
});

test("a job can be cancelled on the session page, and is not called a failure", async (page) => {
  await startRecording(page);
  await emit("line", { id: 1, at: 4, text: "Några ord.", uncertain: [] });
  await cmd("finish");
  await page.waitForSelector("#job");
  await page.focus("#cancel-job");
  await page.keyboard.press("Enter");
  await see(page, ".note", "Bearbetningen avbröts.");
  assert.ok(!(await page.innerText("#view")).includes("misslyckades"));
  assert.equal(await focused(page), "retry");
  assert.equal((await calls("POST", "/api/jobs/1/cancel")).length, 1);
  await eventually(async () => assert.equal(await page.isVisible("#work"), false), 1500);
  await shot(page, "cancelled-light");
  await page.click("#retry");
  await see(page, "#job", "Putsar texten");
});

test("the overview and the menu follow a job, and tell when it has ended", async (page) => {
  await startRecording(page, "Möte ett");
  await emit("line", { id: 1, at: 4, text: "Några ord.", uncertain: [] });
  await cmd("finish");
  await page.waitForSelector("#job");
  await page.click("#menu-overview");
  await see(page, ".line li:first-child", /Möte ett[^]*Bearbetar texten/);
  await see(page, "#work", "Bearbetar texten");
  await shot(page, "overview-job-light");
  await cmd("job", { status: "waiting" });
  await refocus(page);
  await see(page, ".line li:first-child", "Väntar på bearbetning");
  await see(page, "#work", "Väntar på bearbetning");
  await cmd("job", { status: "done" });
  await refocus(page);
  await see(page, "#toast", "Texten är bearbetad");
  await eventually(async () => assert.ok(!(await page.innerText(".line li:first-child")).includes("Bearbetar")));
  await page.click("#toast a");
  await see(page, "h1", "Möte ett");
});

test("the wait for the model doesn't look like a recording, and can be cancelled", async (page) => {
  await cmd("set", { recording: { state: "loading", title: "Provmöte", use_llm: true } });
  await open(page, "#spela-in");
  await eventually(async () => assert.equal(await cmd("streams"), 1));
  await see(page, "h1", "Vänta, inspelningen har inte börjat");
  assert.equal(await page.locator("#stage, #clock, #note, #live").count(), 0);
  assert.ok(!(await page.title()).startsWith("●"));
  await emit("download", { done: 270000000, total: 1080000000 });
  await see(page, "#waiting", /270 av 1\s080 MB/);
  assert.equal(await page.locator("#waiting progress").evaluate((el) => el.value / el.max), 0.25);
  await shot(page, "loading-light");
  await cmd("fail", { "POST /api/recordings/current/stop": { delay: 0.3 } });
  await page.click("#cancel");
  await see(page, "#cancel", "Avbryter…");
  await see(page, "h1", "Avbryter…");
  assert.ok(!/sparad|sista orden/.test(await page.innerText("#view")));
  await cmd("state", { state: "done", session_id: null });
  await see(page, "#recform [role=alert]", "Starten avbröts. Inget spelades in.");
});

test("the form offers to fetch a model that is missing", async (page) => {
  const model = { language: "sv", name: "large", size_mb: 1080, downloaded: false, download: null, error: null };
  await cmd("set", { models: [model] });
  await open(page, "#spela-in");
  await see(page, "#model", /svenska[^]*1\s080 MB/);
  await shot(page, "model-light");
  await page.focus("#model-button");
  await page.keyboard.press("Enter");
  await see(page, "#model", /0 av 1\s080 MB/);
  assert.equal(await focused(page), "model-button");
  await page.click("#model-button"); // cancel
  await see(page, "#model", "Hämta nu");
  await cmd("set", { models: [{ ...model, error: { code: "download_damaged", message: "x" } }] });
  await page.reload();
  await see(page, "#model", "var skadad eller utbytt och har tagits bort");
  await page.click("#lang");
  await see(page, "#model", "was damaged or replaced, and has been deleted");
  await page.click("#lang");
  await cmd("set", { models: [{ ...model, error: { code: "download", message: "x" } }] });
  await page.reload();
  await see(page, "#model", "Är datorn ansluten till internet?");
  await page.selectOption("#f-lang", "en");
  assert.equal(await page.innerText("#model"), "");
  await page.selectOption("#f-lang", "sv");
  await page.click("#model-button");
  await see(page, "#model progress + p", "MB");
  await cmd("set", { models: [{ ...model, downloaded: true }] });
  await eventually(async () => assert.equal(await page.innerText("#model"), ""));
});

test("every page tells in its title that a recording is in progress", async (page) => {
  await startRecording(page, "Hemligt");
  await eventually(async () => assert.equal(await page.title(), "● Spela in – mic2md"));
  await page.click("#menu-overview");
  await eventually(async () => assert.equal(await page.title(), "● Översikt – mic2md"));
  await page.goto(`${base}/#mote-${RELEASE}`);
  await eventually(async () => assert.match(await page.title(), /^● Release/));
  await cmd("state", { state: "finishing" });
  await refocus(page);
  await eventually(async () => assert.match(await page.title(), /^Release/));
});

test("a page that is only open notices a recording that starts elsewhere", async (page) => {
  await page.clock.install();
  await open(page);
  await see(page, ".line", "Releaseplanering");
  await cmd("set", { recording: { state: "recording", session_id: "2026-12-25T10-00-00" } });
  await page.clock.runFor(20000);
  await see(page, "#recbtn", "Inspelning pågår");
  assert.ok((await page.title()).startsWith("●"));
});

test("the whole recording is not asked for again while its events come", async (page) => {
  await page.clock.install();
  await startRecording(page);
  const before = (await calls("GET", "/api/recordings/current")).length;
  await page.clock.runFor(30000);
  await wait(200);
  assert.equal((await calls("GET", "/api/recordings/current")).length, before);
});

test("the page of a session being recorded follows it", async (page) => {
  await startRecording(page, "Pågående");
  const { session_id: id } = await (await fetch(`${base}/api/recordings/current`)).json();
  const template = await (await fetch(`${base}/api/sessions/${BUDGET}`)).json();
  const session = { ...template, id, title: "Pågående", failed_steps: [], original: [{ at: 1, text: "Första.", uncertain: [] }] };
  await cmd("set", { sessions: [session] });
  await page.goto(`${base}/#mote-${id}/original`);
  await see(page, ".note", "Inspelningen pågår just nu");
  await see(page, ".panel", "Första.");
  await cmd("set", { sessions: [{ ...session, original: [...session.original, { at: 5, text: "Andra.", uncertain: [] }] }] });
  await see(page, ".panel", "Andra."); // by itself
  await page.click("text=Till inspelningen");
  await page.waitForSelector("#stage");
});

test("without AI the button only says stop, and missing sentences are counted", async (page) => {
  await cmd("set", CLOUD);
  await open(page, "#spela-in");
  await page.check("#f-sensitive");
  await page.click("#start");
  await page.click("dialog button[value=plain]");
  await page.waitForSelector("#stage");
  assert.equal(await page.innerText("#stop"), "Stoppa");
  await cmd("state", { state: "recording", missing: 2 });
  await see(page, "#view", "2 meningar kunde inte transkriberas");
  await cmd("set", { sessions: [{ ...(await (await fetch(`${base}/api/sessions/${RELEASE}`)).json()), missing: 1 }] });
  await page.goto(`${base}/#mote-${RELEASE}`);
  await see(page, "#view", "1 mening kunde inte transkriberas");
});

test("a file that was changed while recording is a notice on the session's page", async (page) => {
  await startRecording(page);
  await emit("line", { id: 1, at: 1, text: "Några ord.", uncertain: [] });
  await cmd("state", { state: "finishing", error: { code: "edited", message: "English text" } });
  await cmd("finish");
  await see(page, "#edited", "Filen ändrades under inspelningen");
  await page.reload();
  await see(page, "#edited", "Filen ändrades under inspelningen");
  await page.goto(`${base}/#mote-${RELEASE}`);
  await see(page, "h1", "Releaseplanering");
  assert.equal(await page.isVisible("#edited"), false);
});

test("problems with the LLM are in the user's language", async (page) => {
  await cmd("set", { status: { llm_ok: false, llm_code: "llm_model_missing", llm_message: "English text" } });
  await open(page, `#mote-${BUDGET}`);
  await see(page, "#mode", "ollama pull qwen3.5:9b");
  await page.click("#retry");
  await eventually(async () => assert.equal(await cmd("jobs"), 1));
  await cmd("job", { status: "failed", error: { code: "cloud_moved", message: "English text" } });
  await see(page, ".note", "till en annan tjänst än när du startade");
  assert.ok(!(await page.innerText("body")).includes("English text"));
});

test("leaving and coming back keeps the recording, and closes the stream meanwhile", async (page) => {
  await startRecording(page);
  await page.fill("#note", "ett utkast");
  await page.click("#menu-overview");
  await see(page, "h1", "Översikt");
  await eventually(async () => assert.equal(await cmd("streams"), 0));
  await emit("line", { id: 1, at: 2, text: "Sagt medan sidan var borta.", uncertain: [] });
  await page.click("#recbtn");
  await see(page, "#live", "Sagt medan sidan var borta.");
  assert.equal(await page.inputValue("#note"), "ett utkast");
  await page.reload();
  await see(page, "#live", "Sagt medan sidan var borta.");
  await page.click("#menu-overview");
  await see(page, "h1", "Översikt");
  await cmd("state", { state: "done" });
  await page.evaluate(() => dispatchEvent(new Event("focus")));
  await see(page, "#toast", "Inspelningen är sparad");
  await see(page, "#recbtn", "Spela in");
});

test("reconnecting gives the missed lines once", async (page) => {
  await startRecording(page);
  await emit("line", { id: 1, at: 1, text: "Första.", uncertain: [] });
  await see(page, "#live", "Första.");
  await page.fill("#note", "utkast");
  await page.focus("#note");
  await cmd("drop");
  await emit("line", { id: 2, at: 3, text: "Andra.", uncertain: [] });
  await emit("note", { at: 3, text: "en anteckning" });
  await see(page, "#live", "Andra.");
  await see(page, "#notes", "en anteckning");
  // The stream refuses connections for a while; the page starts over from a snapshot.
  await cmd("fail", { "GET /api/recordings/current/events": { status: 503, times: 2 } });
  await cmd("drop");
  await emit("line", { id: 3, at: 5, text: "Tredje.", uncertain: [] });
  await see(page, "#live", "Tredje.");
  await eventually(async () => assert.equal(await cmd("streams"), 1));
  await emit("line", { id: 4, at: 7, text: "Fjärde.", uncertain: [] });
  await see(page, "#live", "Fjärde.");
  assert.equal(await page.locator("#live .ts").count(), 4);
  assert.equal(await page.locator("#notes .tr").count(), 1);
  assert.equal(await page.inputValue("#note"), "utkast");
  assert.equal(await focused(page), "note");
}, { noise: ["503"] });

test("the clock runs and the text follows the bottom", async (page) => {
  await startRecording(page);
  await cmd("state", { state: "recording", elapsed: 3725 });
  await see(page, "#clock", /01:02:0[5-7]/);
  for (let id = 1; id <= 40; id++) await emit("line", { id, at: id, text: `Rad ${id}`, uncertain: [] });
  await see(page, "#live", "Rad 40");
  const gap = () => page.locator("#live").evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight);
  assert.ok((await gap()) < 5);
  await page.locator("#live").evaluate((el) => { el.scrollTop = 0; });
  await emit("line", { id: 41, at: 41, text: "Rad 41", uncertain: [] });
  await see(page, "#live", "Rad 41");
  assert.equal(await page.locator("#live").evaluate((el) => el.scrollTop), 0);
});

test("a failed recording shows its error and the way to what was saved", async (page) => {
  await startRecording(page);
  await emit("problem", { code: "mic_lost", message: "Mikrofonen kopplades från" });
  await see(page, "main", "Mikrofonen kopplades från");
  await cmd("state", { state: "failed", error: "Mikrofonen kopplades från" });
  await see(page, "h1", "Inspelningen avbröts");
  await see(page, "main", "Öppna det som sparades");
  await page.click("#again");
  await see(page, "h1", "Ny inspelning");
  await page.click("#menu-overview");
  await see(page, "h1", "Översikt");
  await page.click("#recbtn");
  await see(page, "h1", "Ny inspelning"); // closed once is enough
});

test("a problem that passes is taken away; text that isn't on disk can be copied", async (page) => {
  await startRecording(page);
  await emit("line", { id: 1, at: 2, text: "Kanske inte sparat.", uncertain: [] });
  await emit("problem", { code: "mic", message: "x" });
  await see(page, "#view [role=alert]", "Försöker öppna den igen");
  await cmd("state", { state: "recording", error: null });
  await eventually(async () => assert.ok(!(await page.locator("#view").innerText()).includes("Försöker")));
  await emit("note", { at: 1, text: "Fråga Erik" });
  await cmd("state", { state: "failed", error: { code: "disk", message: "x" } });
  await see(page, "main", "Är den full?");
  assert.equal(await page.inputValue("#unsaved"), "[00:00:01] Anteckning: Fråga Erik\n[00:00:02] Kanske inte sparat.");
  await see(page, "#view", "Gör plats på disken");
  assert.ok(!(await page.innerText("#view")).includes("är sparat"));
  await shot(page, "disk-light");
});

test("start errors are shown and the form is kept", async (page) => {
  await cmd("fail", { "POST /api/recordings": { status: 422, code: "invalid", message: "title: too long" } });
  await open(page, "#spela-in");
  await eventually(async () => assert.ok(await page.inputValue("#f-title"))); // from the calendar
  await page.fill("#f-title", "Min titel");
  await page.click("#start");
  await see(page, "#recform [role=alert]", "Servern godtog inte uppgifterna");
  assert.equal(await page.inputValue("#f-title"), "Min titel");
  await cmd("fail", { "POST /api/recordings": { status: 409, code: "already_recording" } });
  await page.click("#start");
  await see(page, "#recform [role=alert]", "En inspelning pågår redan");
  await page.click("#menu-overview");
  await see(page, "h1", "Översikt");
  await page.click("#recbtn");
  await eventually(async () => assert.equal(await page.inputValue("#f-title"), "Min titel"));
}, { noise: ["422", "409"] });

test("sensitive text needs consent before it goes to a cloud", async (page) => {
  await cmd("set", { status: { cloud: true, backend: "claude" } });
  await open(page, "#spela-in");
  await see(page, "main", "Texten skickas till Claude (moln)");
  await page.fill("#f-title", "Lönesamtal");
  await page.check("#f-sensitive");
  await page.click("#start");
  await see(page, "dialog", "Hela texten skickas till Claude (moln)");
  await shot(page, "consent-light");
  await page.keyboard.press("Escape");
  await eventually(async () => assert.equal(await page.locator("dialog").count(), 0));
  assert.equal((await calls("POST", "/api/recordings")).length, 0);
  await page.click("#start");
  await page.click("dialog button[value=yes]");
  await page.waitForSelector("#stage");
  const sent = await calls("POST", "/api/recordings");
  assert.deepEqual(sent.map((r) => r.body.allow_cloud), [true]);
  // The server can also be the one that asks.
  await cmd("reset");
  await cmd("fail", { "POST /api/recordings": { status: 409, code: "cloud_consent_required", times: 1 } });
  await page.goto("about:blank");
  await open(page, "#spela-in");
  await page.check("#f-sensitive");
  await page.click("#start");
  await page.click("dialog button[value=yes]");
  await page.waitForSelector("#stage");
  assert.deepEqual((await calls("POST", "/api/recordings")).map((r) => r.body.allow_cloud), [false, true]);
}, { noise: ["409"] });

test("several meetings give a choice; thoughts skip the calendar", async (page) => {
  const event = (title, participants) => ({ title, participants, start: "2026-12-25T10:00:00", end: "2026-12-25T11:00:00" });
  await cmd("set", { calendar: { items: [event("Möte A", ["Anna"]), event("Möte B", ["Bo", "Cia"])] } });
  await open(page, "#spela-in");
  await see(page, "fieldset", "Flera möten pågår");
  assert.equal(await page.inputValue("#f-title"), "");
  await page.check("text=Möte B");
  assert.equal(await page.inputValue("#f-title"), "Möte B");
  assert.equal(await page.inputValue("#f-people"), "Bo, Cia");
  await page.selectOption("#f-type", "thoughts");
  assert.equal(await page.inputValue("#f-title"), "");
  assert.equal(await page.isVisible("#f-people"), false);
  assert.equal(await page.isVisible("fieldset"), false);
  await page.selectOption("#f-type", "meeting");
  assert.equal(await page.inputValue("#f-title"), "Möte B");
  await page.check("text=Inget av dem");
  assert.equal(await page.inputValue("#f-title"), "");
  await cmd("set", { calendar: { items: [], error: "no access" }, devices: [] });
  await page.reload();
  await see(page, "main", "Kalendern kunde inte läsas");
  await see(page, "main", "Ingen mikrofon hittades");
});

test("a note is kept when the recording is stopped somewhere else", async (page) => {
  await startRecording(page);
  await page.fill("#note", "viktig halv anteckning");
  await cmd("state", { state: "finishing" });
  await see(page, "h1", "Sparar inspelningen");
  assert.equal(await page.inputValue("#kept textarea"), "viktig halv anteckning");
  await page.click("#kept-add-0");
  await see(page, "#kept", "Inspelningen finns inte längre");
  await page.click("#menu-overview");
  await see(page, "h1", "Översikt");
  assert.equal(await page.inputValue("#kept textarea"), "viktig halv anteckning");
  const { session_id: id } = await (await fetch(`${base}/api/recordings/current`)).json();
  await cmd("set", { sessions: [{ ...(await (await fetch(`${base}/api/sessions/${BUDGET}`)).json()), id }] });
  await page.goto(`${base}/#mote-${id}/anteckningar`);
  await see(page, ".panel", "Inga egna anteckningar");
  await page.click("#kept-add-0");
  await see(page, ".panel", "viktig halv anteckning");
  assert.equal(await page.isVisible("#kept"), false);
}, { noise: ["404"] });

test("notes that fail while stopping, or are typed meanwhile, are kept", async (page) => {
  await startRecording(page);
  const url = "POST /api/recordings/current/notes";
  await cmd("fail", { [url]: { status: 500, code: "internal", delay: 0.3 } });
  await page.fill("#note", "ett");
  await page.click("#stop");
  await page.fill("#note", "två"); // while the first is on its way
  await see(page, "h1", "Sparar inspelningen");
  assert.deepEqual(await page.locator("#kept textarea").evaluateAll((els) => els.map((el) => el.value)), ["ett", "två"]);
  await cmd("state", { state: "done", session_id: RELEASE });
  await see(page, "#toast", "Inspelningen är sparad"); // an ordinary message leaves the box alone
  assert.equal(await page.locator("#kept textarea").count(), 2);
  await page.click("#kept-discard-0");
  assert.equal(await page.inputValue("#kept textarea"), "två");
}, { noise: ["500"] });

test("notes stay when a restarted server has signed the browser out", async (page) => {
  await startRecording(page);
  await cmd("set", { signed_in: false });
  await page.fill("#note", "ett");
  await page.press("#note", "Enter");
  await see(page, "h1", "Du är inte inloggad");
  await see(page, "#view", "Webbläsaren loggas ut när servern startas om");
  assert.equal(await page.inputValue("#kept textarea"), "ett");
  await cmd("set", { signed_in: true });
  await page.click("#view button");
  await page.waitForSelector("#stage");
  await page.fill("#note", "två");
  await cmd("set", { signed_in: false });
  await refocus(page);
  await see(page, "h1", "Du är inte inloggad");
  assert.deepEqual(await page.locator("#kept textarea").evaluateAll((els) => els.map((el) => el.value)), ["ett", "två"]);
  await cmd("set", { signed_in: true });
  await page.click("#view button");
  await page.waitForSelector("#stage");
  await page.click("#kept-add-0");
  await see(page, "#notes", "ett");
  await page.click("#kept-add-1");
  await see(page, "#notes", "två");
  await page.waitForSelector("#kept", { state: "hidden" });
}, { noise: ["401"] });

test("kept notes: a slow answer doesn't swallow a click, and the order stays", async (page) => {
  await startRecording(page);
  await cmd("fail", { "POST /api/recordings/current/notes": { status: 500 } });
  await page.fill("#note", "ett");
  await page.press("#note", "Enter");
  await eventually(async () => assert.equal(await page.inputValue("#note"), "ett")); // back in the field
  await cmd("set", { signed_in: false });
  await refocus(page);
  await see(page, "h1", "Du är inte inloggad");
  await cmd("fail", {});
  await cmd("set", { signed_in: true });
  await page.click("#view button");
  await page.waitForSelector("#stage");
  await page.fill("#note", "två");
  await cmd("set", { signed_in: false });
  await refocus(page);
  await see(page, "h1", "Du är inte inloggad");
  await cmd("set", { signed_in: true });
  await page.click("#view button");
  await page.waitForSelector("#stage");
  // The note is shown through the event stream before the answer to the call has come.
  let slow = 0;
  await page.route("**/api/recordings/current/notes", async (route) => {
    const response = await route.fetch();
    if (!slow++) await wait(700);
    await route.fulfill({ response });
  });
  await page.click("#kept-add-0");
  await see(page, "#notes", "ett");
  await see(page, "#kept-add-0", "Sparar");
  await page.click("#kept-add-0", { force: true }); // again, while it waits
  await page.click("#kept-add-1");
  await see(page, "#notes", /ett[^]*två/);
  await page.waitForSelector("#kept", { state: "hidden" });
  assert.deepEqual((await sentNotes()).slice(1), ["ett", "två"]);
}, { noise: ["401", "500"] });

test("a note is sent once, and typing goes on while it is saved", async (page) => {
  await startRecording(page);
  await cmd("fail", { "POST /api/recordings/current/notes": { delay: 0.3 } });
  await page.fill("#note", "hej");
  await page.press("#note", "Enter");
  await page.press("#note", "Enter");
  await page.keyboard.type("mer");
  await see(page, "#notes", "hej");
  assert.equal(await page.inputValue("#note"), "mer");
  await page.press("#note", "Enter");
  await page.click("#stop");
  await see(page, "h1", "Sparar inspelningen");
  assert.deepEqual(await sentNotes(), ["hej", "mer"]);
  assert.equal(await page.isVisible("#kept"), false);
});

test("a long kept note can be read and dismissed on a phone", async (page) => {
  await startRecording(page);
  await cmd("fail", { "POST /api/recordings/current/notes": { status: 500 } });
  await page.fill("#note", "ord ".repeat(480));
  await page.click("#stop");
  await see(page, "h1", "Sparar inspelningen");
  const box = await page.locator("#kept textarea").boundingBox();
  assert.ok(box.height < 300 && box.x >= 0 && box.x + box.width <= 380);
  await shot(page, "kept-dark-380");
  await page.click("#kept-discard-0");
  assert.equal(await page.isVisible("#kept"), false);
  // The same for a long ordinary message.
  await page.evaluate(async () => (await import("/js/shell.js")).toast("lång text ".repeat(400)));
  const close = await page.locator("#toast button").boundingBox();
  assert.ok(close.y >= 0 && close.y + close.height <= 800);
}, { viewport: { width: 380, height: 800 }, colorScheme: "dark", noise: ["500"] });

test("the form gives way to a recording started elsewhere", async (page) => {
  await open(page, "#spela-in");
  await page.waitForSelector("#start");
  const other = await page.context().newPage();
  await startRecording(other, "Från en annan flik");
  await other.close();
  await refocus(page);
  await see(page, "#stage", "Från en annan flik");
});

for (const [how, leave] of [
  ["language switch", (page) => page.click("#lang")],
  ["navigation", async (page) => { await page.click("#menu-overview"); await page.click("#recbtn"); }],
]) {
  test(`${how} while starting ends up in the recording`, async (page) => {
    await open(page, "#spela-in");
    await page.fill("#f-title", "Min titel");
    await cmd("fail", { "POST /api/recordings": { delay: 0.6 } });
    await page.click("#start");
    await leave(page);
    await see(page, "#stage", "Min titel");
    assert.equal((await calls("POST", "/api/recordings")).length, 1);
  });
}

test("the menu link for the current page shows it anew", async (page) => {
  await open(page, "#spela-in");
  await page.waitForSelector("#start");
  await page.evaluate(() => { document.querySelector("#start").dataset.old = "1"; });
  await page.click("#recbtn");
  await eventually(async () => assert.equal(await page.locator("#start:not([data-old])").count(), 1));
});

test("refreshing leaves the menu's elements alone", async (page) => {
  await open(page);
  await page.waitForSelector("#mode");
  await page.focus(".logo");
  await cmd("set", CLOUD);
  const box = await page.locator("#recbtn").boundingBox();
  await page.mouse.move(box.x + 20, box.y + 20);
  await refocus(page);
  await page.mouse.down();
  await see(page, "#mode.cloud", "Claude (moln), sonnet");
  await page.mouse.up(); // a click needs the same element for both
  await see(page, "h1", "Ny inspelning");
  await page.focus(".logo");
  await refocus(page);
  await wait(200);
  assert.ok(await page.evaluate(() => document.activeElement.className === "logo"));
});

test("a cloud state that changed needs a new click", async (page) => {
  await open(page, "#spela-in");
  await see(page, "#where", "Texten bearbetas på den här datorn.");
  await cmd("set", CLOUD);
  await page.click("#start");
  await see(page, "#recform [role=alert]", "Det har ändrats vart texten skickas");
  await see(page, "#where", "Texten skickas till Claude (moln), sonnet");
  await see(page, "#mode.cloud", "Claude");
  assert.equal(await page.locator("#stage").count(), 0);
  await page.click("#start");
  await page.waitForSelector("#stage");
  assert.deepEqual((await calls("POST", "/api/recordings")).map((r) => r.body.cloud_shown), [false, true]);
}, { noise: ["409"] });

test("the line about the cloud follows the status", async (page) => {
  await open(page, "#spela-in");
  await see(page, "#where", "på den här datorn");
  await cmd("set", CLOUD);
  await refocus(page);
  await see(page, "#where", "Claude (moln)");
});

test("nothing is sent while the status can't be read", async (page) => {
  await cmd("fail", { "GET /api/status": { status: 500 } });
  await open(page, "#spela-in");
  await see(page, "#mode", "Okänt om texten lämnar datorn");
  await page.click("#start");
  await see(page, "#recform [role=alert]", "Inget skickas förrän det går");
  await cmd("set", CLOUD);
  await cmd("fail", {});
  await page.click("#start");
  await see(page, "#recform [role=alert]", "Läs raden om det");
  assert.equal((await calls("POST", "/api/recordings")).length, 0);
  await page.click("#start");
  await page.waitForSelector("#stage");
}, { noise: ["500"] });

test("Ollama in the cloud is not called this computer, and AI can be left out", async (page) => {
  await cmd("set", { status: { cloud: true, backend: "ollama", model: "gpt-oss:120b-cloud" } });
  await open(page, "#spela-in");
  await see(page, "#mode", "Ollama, gpt-oss:120b-cloud");
  await see(page, "#where", "Texten skickas till Ollama, gpt-oss:120b-cloud");
  await page.check("#f-sensitive");
  await page.click("#start");
  await see(page, "dialog", "Hela texten skickas till Ollama, gpt-oss:120b-cloud");
  assert.ok(!(await page.innerText("body")).includes("den här datorn"));
  await page.click("dialog button[value=plain]");
  await page.waitForSelector("#stage");
  const [{ body }] = await calls("POST", "/api/recordings");
  assert.deepEqual([body.use_llm, body.allow_cloud, body.cloud_shown], [false, false, true]);
});

test("a calendar choice leaves typed text alone", async (page) => {
  const event = (title, participants) => ({ title, participants, start: "2026-12-25T10:00:00", end: "2026-12-25T11:00:00" });
  await cmd("set", { calendar: { items: [event("Möte A", ["Anna"]), event("Möte B", ["Bo"])] } });
  await open(page, "#spela-in");
  await page.waitForSelector("fieldset");
  await page.fill("#f-title", "Min egen titel");
  await page.check("text=Möte A");
  await page.check("text=Inget av dem");
  assert.equal(await page.inputValue("#f-title"), "Min egen titel");
  assert.equal(await page.inputValue("#f-people"), "");
  await page.click("#menu-overview");
  await see(page, "h1", "Översikt");
  await page.click("#recbtn");
  await page.waitForSelector("fieldset");
  assert.ok(await page.isChecked("text=Inget av dem"));
});

test("tag field: ninth tag, held Backspace, pasted lines, half a tag and Safari's Enter", async (page) => {
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await open(page, "#spela-in");
  const input = page.locator("[role=combobox]");
  await input.fill("a1,a2,a3,a4,a5,a6,a7,a8,a9");
  await page.click("#start");
  await see(page, "#recform [role=alert]", "Högst åtta taggar");
  assert.equal(await focused(page), await input.getAttribute("id"));
  assert.equal((await calls("POST", "/api/recordings")).length, 0);
  for (let i = 0; i < 6; i++) await page.keyboard.down("Backspace");
  await page.keyboard.up("Backspace");
  assert.equal((await chips(page)).length, 8);
  for (let i = 0; i < 8; i++) await page.keyboard.press("Backspace");
  assert.equal((await chips(page)).length, 0);
  await page.evaluate(() => navigator.clipboard.writeText("Budget\nkund\r\nnytt namn\n"));
  await page.keyboard.press("Control+v");
  await page.keyboard.press("Enter");
  assert.deepEqual(await chips(page), ["budget", "kund", "nytt-namn"]);
  await input.fill("日本");
  await input.evaluate((el) => el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", keyCode: 229, bubbles: true })));
  assert.equal(await input.inputValue(), "日本");
  await page.click("#lang");
  await see(page, "h1", "New recording");
  assert.equal(await input.inputValue(), "日本");
  const size = await page.locator(".chips button").first().boundingBox();
  assert.ok(size.width >= 44 && size.height >= 44);
});

test("an old answer does not bring a finished recording back", async (page) => {
  await startRecording(page);
  await cmd("fail", { "GET /api/status": { delay: 0.8 } });
  await refocus(page);
  await wait(200);
  await cmd("state", { state: "failed", error: "Fel" });
  await see(page, "h1", "Inspelningen avbröts");
  for (let i = 0; i < 12; i++) {
    assert.equal(await page.innerText("#recbtn"), "Spela in");
    await wait(100);
  }
  // And the recording is shown at once, although the status is slow.
  await page.click("#menu-overview");
  await cmd("state", { state: "recording" });
  await refocus(page);
  await eventually(async () => assert.equal(await page.innerText("#recbtn"), "Inspelning pågår"), 500);
});

test("the keyboard focus survives start and stop", async (page) => {
  await open(page, "#spela-in");
  await page.waitForSelector("#start");
  await cmd("fail", { "POST /api/recordings": { status: 500, delay: 0.3, times: 1 } });
  await page.focus("#start");
  await page.keyboard.press("Enter");
  await see(page, "#recform [role=alert]", "fel");
  assert.equal(await focused(page), "start");
  await cmd("fail", { "POST /api/recordings": { delay: 0.3 }, "POST /api/recordings/current/stop": { delay: 0.3 } });
  await page.keyboard.press("Enter");
  await page.waitForSelector("#stage");
  assert.equal(await focused(page), "H1");
  await page.focus("#stop");
  await page.keyboard.press("Enter");
  await see(page, "h1", "Sparar inspelningen");
  assert.equal(await focused(page), "H1");
}, { noise: ["500"] });

test("a hidden tab closes its stream and catches up when it is shown", async (page) => {
  await startRecording(page);
  const show = (hidden) => page.evaluate((value) => {
    Object.defineProperty(document, "hidden", { value, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
  await show(true);
  await eventually(async () => assert.equal(await cmd("streams"), 0));
  await emit("line", { id: 1, at: 1, text: "Sagt i skymundan.", uncertain: [] });
  await wait(200);
  assert.ok(!(await page.innerText("#live")).includes("skymundan"));
  await show(false);
  await see(page, "#live", "Sagt i skymundan.");
  await eventually(async () => assert.equal(await cmd("streams"), 1));
});

test("the place in the text is kept when the stream starts over, and 2.4 is one word", async (page) => {
  await startRecording(page);
  await emit("line", { id: 0, at: 0, text: "Vi släpper 2.4 på fredag, Erik.", uncertain: ["24", "erik"] });
  for (let id = 1; id <= 50; id++) await emit("line", { id, at: id, text: `Rad ${id}`, uncertain: [] });
  await see(page, "#live", "Rad 50");
  assert.deepEqual(await page.locator("#live .unsure").evaluateAll((els) => els.map((el) => el.firstChild.data)), ["2.4", "Erik"]);
  await page.locator("#live").evaluate((el) => { el.scrollTop = 100; });
  await cmd("fail", { "GET /api/recordings/current/events": { status: 503, times: 1 } });
  await cmd("drop");
  await emit("line", { id: 51, at: 51, text: "Rad 51", uncertain: [] });
  await see(page, "#live", "Rad 51");
  await eventually(async () => assert.equal(await cmd("streams"), 1));
  await wait(100);
  assert.equal(await page.locator("#live").evaluate((el) => el.scrollTop), 100);
}, { noise: ["503"] });

// ---------------------------------------------------------------- session

test("session page: tabs, uncertain words and times that lead to the original", async (page) => {
  await open(page);
  await page.click(`[data-id="${RELEASE}"] a`);
  await see(page, ".panel", "Version 2.4 släpps");
  await eventually(async () => assert.equal(await focused(page), "title"));
  await see(page, ".panel", "Anna Berg (ej bekräftad)");
  await shot(page, "session-light");
  await page.click("#tab-putsad");
  assert.equal(await focused(page), "tab-putsad");
  assert.deepEqual(await page.locator(".prose :is(h1,h2,h3)").evaluateAll((els) => els.map((el) => el.tagName)), ["H2", "H3", "H3"]);
  await page.click(".prose h3 >> text=00:16:20");
  await see(page, ".tr.on", "vi flyttar till fjortonde januari");
  assert.ok(await page.locator(".tr.on").evaluate((el) => el === document.activeElement));
  assert.deepEqual(await page.locator(".unsure").evaluateAll((els) => els.map((el) => el.firstChild.data)), ["testperioden", "Sara"]);
  await shot(page, "original-light");
  await page.goBack();
  await see(page, "[aria-selected=true]", "Putsad text");
  await page.focus("#tab-putsad");
  await page.keyboard.press("End");
  await see(page, ".panel", "Kolla med supporten");
  assert.equal(await focused(page), "tab-anteckningar");
  await page.keyboard.press("ArrowRight");
  await see(page, "[aria-selected=true]", "Sammanfattning");
  await page.click("a.tag >> text=inloggning");
  await see(page, ".filters", "Tagg: inloggning");
});

test("sessions without actions, summary or original", async (page) => {
  await open(page, "#mote-2026-12-21T16-20-00");
  await see(page, ".panel", "Sökningen bör gå igenom");
  assert.ok(!(await page.innerText(".panel")).includes("Åtgärder"));
  await page.click("#tab-original");
  await see(page, ".panel", "Originaltexten sparades inte");
  await open(page, `#mote-${SECRET}`);
  await see(page, "h1", "Lönesamtal med Erik");
  await see(page, ".head", "Känslig, neutral titel i listor");
  assert.equal(await page.title(), "Enskilt samtal – mic2md");
  await open(page, "#mote-2020-01-01T10-00-00");
  await see(page, "h1", "Inspelningen finns inte");
}, { noise: ["404"] });

test("actions and decisions show without a summary, too", async (page) => {
  await page.route(`**/api/sessions/${RELEASE}`, async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), has_summary: false, summary: null, summary_html: null } });
  });
  await open(page, `#mote-${RELEASE}`);
  await see(page, "[aria-selected=true]", "Sammanfattning"); // not hidden behind a tab
  await see(page, ".panel", "Ingen sammanfattning än");
  await see(page, ".panel", "Rätta inloggningsfelet");
  await see(page, ".panel", "senast 2027-01-08");
  await see(page, ".panel", "Releasen flyttas till den 14 januari");
  await shot(page, "actions-only");
});

test("text that isn't on the disk is told about on the overview and on the session page", async (page) => {
  await cmd("set", { status: { unsaved: [SECRET] } });
  await open(page);
  await see(page, "#view [role=alert]", "disken var full");
  assert.ok(!(await page.innerText("#view [role=alert]")).includes("Lönesamtal"));
  await page.route(`**/api/sessions/${SECRET}`, async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), unsaved: [{ at: 61, text: "Bara här.", uncertain: [] }] } });
  });
  await shot(page, "unsaved-overview");
  await page.click("#view [role=alert] a");
  await eventually(async () => assert.equal(await page.inputValue("#unsaved"), "[00:01:01] Bara här."));
  await shot(page, "unsaved-session");
  await page.unroute(`**/api/sessions/${SECRET}`);
  await eventually(async () => assert.equal(await page.locator("#unsaved").count(), 0)); // it is saved now
});

/** The page asks what goes on when it gets the focus, and else every few seconds. */
const askNow = (page) => page.evaluate(() => { dispatchEvent(new Event("focus")); });

test("narrow in English: the menu fits while recording, and the next recording takes the message away", async (page) => {
  await page.setViewportSize({ width: 380, height: 800 });
  await startRecording(page);
  await page.click("#lang");
  const box = (selector) => page.locator(selector).boundingBox();
  await see(page, "#recbtn", "Recording…");
  const [logo, language, button] = [await box(".logo"), await box("#lang"), await box("#recbtn")];
  assert.ok(logo.x + logo.width <= language.x && language.x + language.width <= button.x);
  await emit("line", { id: 1, at: 1, text: "Hej.", uncertain: [] });
  await cmd("finish");
  await see(page, "#toast", "saved");
  await see(page, "#work", "Processing the text");
  const rows = () => page.locator("#side nav a").evaluateAll((all) => new Set(all.map((a) => a.getBoundingClientRect().y)).size);
  assert.equal(await rows(), 1); // every entry in view, on one row
  await page.click("#lang");
  await see(page, "#side nav", "Inställningar");
  assert.equal(await rows(), 1);
  await page.click("#lang");
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await shot(page, "narrow-menu-en");
  await page.click("#recbtn"); // from the session's page, which tells about the job itself
  await page.waitForSelector("#start");
  await cmd("job", { status: "done" });
  await askNow(page);
  await see(page, "#toast", "The text has been processed");
  await page.click("#start");
  await page.waitForSelector("#stage");
  await page.waitForSelector("#toast button", { state: "detached" });
  await page.click("#lang");
});

test("news about the last recording that comes during the next one is shown beside its controls", async (page) => {
  await page.setViewportSize({ width: 380, height: 800 });
  await startRecording(page);
  await emit("line", { id: 1, at: 1, text: "Hej.", uncertain: [] });
  await cmd("finish");
  await see(page, "#work", "Bearbetar texten");
  await page.click("#recbtn");
  await page.waitForSelector("#start");
  const release = await hold(page, "**/api/jobs/1", "GET"); // slow: it is answered when the recording is on
  await cmd("job", { status: "done" });
  await page.click("#start");
  await page.waitForSelector("#stage");
  await askNow(page);
  release();
  await see(page, "#toast", "Texten är bearbetad");
  const [message, stop] = [await page.locator("#toast").boundingBox(), await page.locator("#stop").boundingBox()];
  assert.ok(stop.y + stop.height <= message.y);
  await page.click("#toast button");
  await page.waitForSelector("#toast button", { state: "detached" });
});

test("retry on the session page", async (page) => {
  await cmd("set", { status: { cloud: true, backend: "claude" } });
  await cmd("fail", { [`POST /api/sessions/${BUDGET}/process`]: { status: 409, code: "cloud_consent_required", times: 1 } });
  await open(page, `#mote-${BUDGET}`);
  await see(page, "[aria-selected=true]", "Originaltext");
  await page.click("#retry");
  await page.click("dialog button[value=yes]");
  await see(page, ".note", "Bearbetar texten");
  await eventually(async () => assert.equal(await cmd("jobs"), 1));
  await cmd("job", { status: "done" });
  await see(page, ".panel", "Budgeten ligger något över plan");
  assert.equal(await page.locator("#retry").count(), 0);
}, { noise: ["409"] });

test("hostile text runs nothing", async (page) => {
  await open(page);
  await see(page, ".line", "<script>window.pwned=1</script>");
  for (const tab of ["sammanfattning", "putsad", "original", "anteckningar"]) {
    await open(page, `#mote-${HOSTILE}/${tab}`);
    await see(page, "h1", "<img src=x");
    assert.equal(await page.locator("main :is(img, script, b)").count(), 0);
  }
  await open(page, `#mote-${HOSTILE}/putsad`);
  const links = page.locator(".prose a");
  await eventually(async () => assert.equal(await links.count(), 2));
  assert.equal(await links.nth(0).getAttribute("rel"), "noopener noreferrer");
  assert.equal(await links.nth(1).getAttribute("href"), null); // not a page in this app
  await cmd("set", { tags: [["<img src=x onerror=window.pwned=1>", 3]] });
  await startRecording(page, "<img src=x onerror=window.pwned=1>");
  await emit("line", { id: 1, at: 1, text: "<img src=x onerror=window.pwned=1>", uncertain: ["img"] });
  await emit("note", { at: 1, text: "<script>window.pwned=1</script>" });
  await see(page, "#notes", "<script>");
  assert.equal(await page.locator("main :is(img, script)").count(), 0);
  assert.equal(await page.evaluate(() => window.pwned), undefined);
});

test("a job the server has forgotten, one that fails and one that is cancelled", async (page) => {
  await open(page, `#mote-${BUDGET}`);
  await cmd("fail", { "GET /api/jobs/1": { status: 404, code: "not_found" } });
  await page.click("#retry");
  await see(page, ".note", "Servern har startats om");
  assert.equal(await page.locator("#retry").count(), 1);
  await page.reload(); // the session still says that the job is running
  await see(page, ".note", "Servern har startats om");
  await wait(1500);
  assert.equal(await page.locator("#retry").count(), 1);
  await cmd("fail", {});
  await page.click("#retry");
  await eventually(async () => assert.equal(await cmd("jobs"), 2));
  await cmd("job", { status: "failed", error: { code: "new_code", message: "Något nytt." } });
  await see(page, ".note", "Bearbetningen misslyckades. Något nytt.");
  await page.click("#retry");
  await eventually(async () => assert.equal(await cmd("jobs"), 3));
  await cmd("job", { status: "cancelled" });
  await see(page, ".note", "Bearbetningen avbröts.");
}, { noise: ["404"] });

test("a sensitive session's tags are not links, and lists show no people", async (page) => {
  await open(page, `#mote-${SECRET}`);
  await see(page, ".head", "lön");
  assert.equal(await page.locator(".head a").count(), 0);
  await open(page);
  assert.ok(!(await page.innerText(`[data-id="${SECRET}"]`)).includes("Erik"));
});

test("Back from a time in the original returns to the link", async (page) => {
  await open(page, `#mote-${RELEASE}/putsad`);
  await page.click(".prose h3 >> text=00:16:20");
  await see(page, ".tr.on", "fjortonde januari");
  await page.goBack();
  await see(page, "[aria-selected=true]", "Putsad text");
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "00:16:20");
});

test("two files with the same name are explained", async (page) => {
  const twin = { ...(await (await fetch(`${base}/api/sessions/${RELEASE}`)).json()), duplicate: true };
  await cmd("set", { sessions: [twin, { ...twin, title: "Kopian" }] });
  await open(page);
  await see(page, ".line", "Kopian");
  assert.equal(await page.locator(".line li").count(), 2);
  assert.equal(await page.locator(".line a").count(), 0);
  await see(page, ".line", `Två filer heter ${RELEASE}.md`);
  await shot(page, "duplicate-light");
  await open(page, `#mote-${RELEASE}`);
  await see(page, "h1", "Två inspelningar har samma namn");
  await see(page, "main", "Ta bort eller byt namn på en av dem");
  assert.ok(!(await page.innerText("body")).includes("reindex"));
}, { noise: ["409"] });

test("a filter that fails does not leave the old list", async (page) => {
  await open(page);
  await see(page, ".line", "Releaseplanering");
  await cmd("fail", { "GET /api/sessions": { status: 500, code: "internal", message: "Internal error" } });
  await page.selectOption("#filter-type", "thoughts");
  await see(page, "main", "Något gick fel i servern");
  assert.equal(await page.locator(".line li").count(), 0);
  assert.ok(!(await page.innerText("main")).includes("Internal"));
  await cmd("fail", {});
  await page.click("#reload");
  await eventually(async () => assert.equal(await page.locator(".line li").count(), 1));
  await page.goto(`${base}/#mote-../original`);
  await see(page, "h1", "Sidan finns inte");
}, { noise: ["500"] });

test("active content in the server's HTML is taken out", async (page) => {
  const bad = ["script", "style", "iframe", "object", "embed", "form", "meta", "base", "link", "img", "svg"];
  const session = await (await fetch(`${base}/api/sessions/${RELEASE}`)).json();
  await cmd("set", { sessions: [{ ...session, body_html: `<p>kvar</p>${bad.map((tag) => `<${tag}></${tag}>`).join("")}` }] });
  await open(page, `#mote-${RELEASE}/putsad`);
  await see(page, ".prose", "kvar");
  assert.equal(await page.locator(bad.map((tag) => `.prose ${tag}`).join()).count(), 0);
});

test("the fake server refuses other hosts and unknown names", async () => {
  const evil = await fetch(`${base}/__test/set`, { method: "POST", body: "{}", headers: { Origin: "https://evil.example" } });
  assert.equal(evil.status, 403);
  assert.equal((await fetch(`${base}/__test/set`, { method: "POST", body: '{"lock": 1}' })).status, 422);
});

// ---------------------------------------------------------------- looks

// ---------------------------------------------------------------- change, delete, process again

const patches = (id) => calls("PATCH", `/api/sessions/${id}`).then((all) => all.map((r) => r.body));

test("details: only what was changed is sent, and the tags are the tag field's", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await page.click("#edit-details");
  assert.equal(await focused(page), "e-title");
  await page.fill("#e-title", "Release 2.4 <b>");
  await page.click("#details .chips button");
  await page.fill("#details [role=combobox]", "Ny Tagg");
  await page.click("#e-save");
  await see(page, "#view h1", "Release 2.4 <b>");
  await see(page, "#view", "ny-tagg");
  assert.equal(await focused(page), "edit-details");
  const [sent] = await patches(RELEASE);
  assert.deepEqual(Object.keys(sent), ["revision", "title", "tags"]);
  assert.equal(sent.tags.at(-1), "ny-tagg");
  await page.click("#edit-details");
  await page.click("#e-save"); // nothing changed: nothing sent
  await page.waitForSelector("#e-save", { state: "detached" });
  assert.equal((await patches(RELEASE)).length, 1);
});

test("a change somewhere else to another field is kept, one to the same field gives a choice", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await page.click("#edit-details");
  await page.fill("#e-title", "Min titel");
  await cmd("edit", { id: RELEASE, participants: ["Någon Annan"] });
  await page.click("#e-save");
  await see(page, "#view h1", "Min titel");
  await see(page, "#view", "Någon Annan");

  await page.click("#edit-details");
  await page.fill("#e-title", "Min nya titel");
  await cmd("edit", { id: RELEASE, title: "Deras titel", tags: ["deras"] });
  await page.click("#e-save");
  await see(page, "#e-clash", /ändrats någon annanstans[^]*Deras titel/);
  assert.equal(await page.inputValue("#e-title"), "Min nya titel");
  assert.equal(await focused(page), "e-mine");
  assert.deepEqual(await page.evaluate(lowContrast), []);
  await shot(page, "clash-details");
  await page.click("#e-use");
  assert.equal(await page.inputValue("#e-title"), "Deras titel");
  await page.fill("#e-title", "Till slut");
  await page.click("#e-save");
  await see(page, "#view h1", "Till slut");
  await see(page, "#view", "deras");
}, { noise: ["409"] });

test("the summary and the text: both versions are shown when they clash", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await page.click("#edit-sammanfattning");
  assert.equal(await focused(page), "edit-summary");
  await page.fill("#edit-summary", "Min <img src=x onerror=alert(1)> text");
  await cmd("edit", { id: RELEASE, summary: "Deras text" });
  await page.click("#edit-summary-save");
  await see(page, "#edit-summary-clash", "ändrats någon annanstans");
  assert.equal(await page.inputValue("#edit-summary-theirs"), "Deras text");
  assert.equal(await page.inputValue("#edit-summary"), "Min <img src=x onerror=alert(1)> text");
  assert.equal(await focused(page), "edit-summary-mine");
  assert.deepEqual(await page.evaluate(lowContrast), []);
  await shot(page, "clash-text");
  await page.click("#edit-summary-mine");
  await see(page, "#panel", "Min <img src=x onerror=alert(1)> text");
  assert.equal(await page.locator("#panel img").count(), 0);
  assert.equal(await focused(page), "edit-sammanfattning");

  await page.click("#tab-putsad");
  await page.click("#edit-putsad");
  await page.fill("#edit-body", "  ");
  await page.click("#edit-body-save");
  await see(page, "#panel", "allt du skrev finns kvar här. Texten kan inte vara tom.");
  await page.fill("#edit-body", "Rättad text");
  await cmd("edit", { id: RELEASE, body_markdown: "Annan text" });
  await page.click("#edit-body-save");
  await page.click("#edit-body-use");
  await page.waitForSelector("#edit-body", { state: "detached" });
  assert.equal((await patches(RELEASE)).filter((b) => b.body === "Rättad text").length, 1); // refused
}, { noise: ["409", "422"] });

for (const [status, code, says] of [
  [409, "busy", "används just nu"], [409, "not_editable", "Ändra den i en textredigerare"],
  [404, "not_found", "har fått ett nytt namn"], [500, "internal", "allt du skrev finns kvar"],
]) {
  test(`what was typed stays when saving fails (${code})`, async (page) => {
    await open(page, `#mote-${BUDGET}`);
    await page.click("#tab-original");
    await page.click("#edit-original");
    await page.fill("#edit-body", "[00:00:20] Rättat");
    await cmd("fail", { [`PATCH /api/sessions/${BUDGET}`]: { status, code } });
    await page.click("#edit-body-save");
    await see(page, "#panel [role=alert]", says);
    assert.equal(await page.inputValue("#edit-body"), "[00:00:20] Rättat");
    assert.equal(await focused(page), "edit-body-save");
    await cmd("fail", {});
    await page.click("#edit-body-save");
    await see(page, "#panel", "Rättat");
  }, { noise: [String(status)] });
}

test("leaving with unsaved changes asks first", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await page.click("#edit-sammanfattning");
  await page.click("#home, #side nav a >> nth=0"); // nothing typed: no question
  await see(page, "#view h1", "Översikt");
  await open(page, `#mote-${RELEASE}`);
  await page.click("#edit-sammanfattning");
  await page.fill("#edit-summary", "Halvfärdigt");
  await page.click("#side nav a[href='#installningar']");
  await see(page, "dialog", "inte är sparade");
  await page.keyboard.press("Escape");
  await eventually(() => assert.match(page.url(), new RegExp(`#mote-${RELEASE}$`)));
  assert.equal(await page.inputValue("#edit-summary"), "Halvfärdigt");
  await page.click("#lang"); // the page is made anew, with the draft
  await eventually(async () => assert.equal(await page.inputValue("#edit-summary"), "Halvfärdigt"));
  await page.click("#side nav a[href='#installningar']");
  await page.click("dialog button:has-text('Discard')");
  await see(page, "#view h1", "Settings");
  await page.goBack();
  await see(page, "#view h1", "Releaseplanering");
  assert.equal(await page.locator("#edit-summary").count(), 0);
  let asked = 0;
  page.on("dialog", (dialog) => { asked++; dialog.accept(); });
  await page.click("#edit-sammanfattning");
  await page.fill("#edit-summary", "Igen");
  await page.reload();
  assert.equal(asked, 1);
});

test("marking as sensitive gives a new address, and the old one is not left in the history", async (page) => {
  await open(page);
  await page.click(`[data-id="${RELEASE}"] a`);
  await page.click("#more");
  await page.click("#do-hide");
  await eventually(() => assert.match(page.url(), /#mote-2026-12-22T10-00-00$/));
  await see(page, "#toast", "Titeln syns inte längre i listor");
  await page.goBack();
  await see(page, "#view h1", "Översikt");
  assert.ok(!(await page.innerText("main")).includes("Releaseplanering"));
  await page.goto(`${base}/#mote-${RELEASE}`); // typed or bookmarked
  await eventually(() => assert.match(page.url(), /#mote-2026-12-22T10-00-00$/));
  await see(page, "#view h1", "Releaseplanering");
});

test("a file that kept its name is told about, and can be tried again", async (page) => {
  await cmd("edit", { id: RELEASE, name_shows_title: true });
  await open(page, `#mote-${RELEASE}`);
  await page.click("#more");
  await page.click("#do-hide");
  await see(page, "#toast", "kunde inte byta namn än");
  await see(page, "#name-note", "har fortfarande en del av titeln");
  await cmd("edit", { id: RELEASE, name_shows_title: false });
  await page.click("#hide-name");
  await eventually(() => assert.match(page.url(), /T10-00-00$/));
}, { noise: ["409"] });

test("delete can be undone in the message and on the overview", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await page.click("#more");
  assert.equal(await page.getAttribute("#more", "aria-expanded"), "true");
  await page.click("#do-delete");
  await see(page, "#view h1", "Översikt");
  await see(page, "#toast", "är borttagen");
  await see(page, "#deleted", "Releaseplanering 2.4");
  assert.equal(await page.locator(`[data-id="${RELEASE}"]`).count(), 0);
  assert.deepEqual(await page.evaluate(lowContrast), []);
  await shot(page, "deleted");
  await page.click("#undo");
  await see(page, "#view h1", "Releaseplanering 2.4");
  await page.click("#more");
  await page.click("#do-delete");
  await page.click("#deleted button");
  await see(page, "#toast", "är tillbaka");
  await see(page, `[data-id="${RELEASE}"]`, "Releaseplanering");
  assert.equal(await page.locator("#deleted button").count(), 0);
  // a sensitive one keeps its neutral title
  await open(page, `#mote-${SECRET}`);
  await page.click("#more");
  await page.click("#do-delete");
  await page.waitForSelector("#deleted button");
  assert.ok(!(await page.innerText("body")).includes("Lönesamtal"));
});

test("a session that changed since it was shown is not deleted", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await cmd("edit", { id: RELEASE, title: "Ny titel" });
  await page.click("#more");
  await page.click("#do-delete");
  await see(page, "#toast", "togs inte bort");
  await see(page, "#view h1", "Ny titel");
}, { noise: ["409"] });

test("process again: the steps, the cloud and the user's own changes", async (page) => {
  await cmd("set", CLOUD);
  await cmd("edit", { id: RELEASE, summary_edited: true });
  await open(page, `#mote-${RELEASE}`);
  await see(page, "#mode", "Claude");
  await page.click("#more");
  await page.click("#do-process");
  await see(page, "dialog", /Du har ändrat den här texten[^]*Texten skickas till Claude/);
  assert.deepEqual(await page.evaluate(lowContrast), []);
  await page.uncheck("#step-actions");
  await page.check("#step-tags");
  await page.click("dialog .pri");
  await see(page, "dialog", "Ersätta dina ändringar?");
  await page.click("dialog button:has-text('Ersätt mina')");
  await see(page, "#view", "Bearbetar texten");
  const sent = (await calls("POST", `/api/sessions/${RELEASE}/process`)).map((r) => r.body);
  assert.deepEqual(sent.map((b) => [b.steps, b.replace_edited ?? false, b.cloud_shown]), [[["tags", "summary"], false, true], [["tags", "summary"], true, true]]);
  assert.equal(await page.locator("#edit-sammanfattning").count(), 0); // not while it is written
}, { noise: ["409"] });

// ---------------------------------------------------------------- export and import

test("export: files, the clipboard, and what is left out", async (page) => {
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
  await open(page, `#mote-${RELEASE}`);
  await page.click("#export");
  assert.equal(await page.isChecked("#x-notes"), false);
  assert.equal(await page.isVisible("#x-warning"), false);
  await page.click("#x-copy");
  await see(page, "#toast", "Kopierat");
  assert.match(await page.evaluate(() => navigator.clipboard.readText()), /^# Releaseplanering 2.4\n/);
  assert.equal(await focused(page), "export");
  for (const kind of ["md", "docx"]) {
    await page.click("#export");
    await page.setChecked("#x-notes", kind === "md");
    const [download] = await Promise.all([page.waitForEvent("download"), page.click(`#x-${kind}`)]);
    assert.equal(download.suggestedFilename(), `2026-12-22 Releaseplanering 2.4.${kind}`);
  }
  await page.click("#export");
  await page.keyboard.press("Escape");
  assert.equal(await page.isVisible("#export-box"), false);
  assert.equal(await focused(page), "export");
  await open(page, `#mote-${SECRET}`);
  await page.click("#export");
  await see(page, "#x-warning", "skyddas inte längre av mic2md");
});

test("print shows only the exported page, black on white, and cleans up", async (page) => {
  await page.addInitScript(() => { window.print = () => { window.printed = document.title; }; });
  await page.emulateMedia({ colorScheme: "dark" });
  await cmd("edit", { id: HOSTILE, summary_html: "<p>Snäll text</p><script>window.hacked = 1</script><img src=x onerror='window.hacked = 1'><p style='color:red' onclick='x'>Mer</p>" });
  await open(page, `#mote-${HOSTILE}`);
  await page.click("#export");
  await page.click("#x-print");
  await eventually(async () => assert.ok(await page.evaluate(() => window.printed)));
  assert.equal(await page.isVisible("#print"), false); // only on paper
  assert.equal(await page.locator("#print :is(script, img, style, [onclick], [style])").count(), 0);
  await page.emulateMedia({ media: "print", colorScheme: "dark" });
  assert.equal(await page.isVisible("#side"), false);
  await see(page, "#print", "Snäll text");
  assert.deepEqual(await page.evaluate(() => [getComputedStyle(document.body).backgroundColor, getComputedStyle(document.querySelector("#print p")).color]), ["rgb(255, 255, 255)", "rgb(26, 26, 26)"]);
  await page.evaluate(() => dispatchEvent(new Event("afterprint")));
  assert.equal(await page.locator("#print > *").count(), 0);
  assert.equal(await page.evaluate(() => window.hacked), undefined);
}, { noise: ["Applying inline style"] }); // the policy at work

test("import: pasted text with details, and what happens after", async (page) => {
  await open(page);
  await page.click("#import");
  await page.click("#i-send");
  await see(page, "#importform [role=alert]", "Klistra in en text");
  await page.fill("#i-text", "---\ndate: i tisdags\n---\nHej <b>där</b>");
  await see(page, "#importform", "Texten börjar med uppgifter");
  await page.fill("#i-title", "Gammalt möte");
  await page.fill("#importform [role=combobox]", "Arkiv");
  await page.check("#i-sensitive");
  await page.click("#i-send");
  await see(page, "#importform [role=alert]", "Fyll i datum och tid");
  assert.equal(await focused(page), "i-started");
  await page.fill("#i-started", "2026-11-03T09:30");
  await shot(page, "import");
  await page.click("#i-send");
  await see(page, "#view h1", "Gammalt möte");
  const sent = (await calls("POST", "/api/import")).at(-1).body;
  assert.deepEqual([sent.title, sent.tags, sent.sensitive, sent.type, sent.language], ["Gammalt möte", ["arkiv"], true, "meeting", "sv"]);
  assert.match(sent.started, /^2026-11-03T09:30/);
  await see(page, "#view", "Bearbetar texten");
}, { noise: ["422"] });

test("import: a file is checked before it is read, and nothing is processed without the tick", async (page) => {
  await open(page, "#importera");
  const pick = (name, buffer) => page.setInputFiles("#i-file", { name, mimeType: "", buffer });
  await pick("x.pdf", Buffer.from("x"));
  await see(page, "#importform", "slutar på .md eller .txt");
  await pick("x.txt", Buffer.alloc(2 * 1024 * 1024 + 1, 97));
  await see(page, "#importform", /för stor[^]*Högst 2 MB/);
  await pick("x.txt", Buffer.from([0x68, 0xff, 0xfe]));
  await see(page, "#importform", "inte vanlig text i UTF-8");
  assert.equal(await page.inputValue("#i-text"), "");
  await pick("protokoll.md", Buffer.from("Vi sågs i går."));
  await see(page, "#importform", "protokoll.md är inläst");
  assert.equal(await page.inputValue("#i-text"), "Vi sågs i går.");
  await page.uncheck("#i-process");
  await page.click("#side nav a[href='#installningar']");
  await see(page, "#view h1", "Inställningar");
  await page.goBack(); // the form is kept
  assert.equal(await page.inputValue("#i-text"), "Vi sågs i går.");
  await page.click("#i-send");
  await see(page, "#toast", "Texten är importerad");
  const all = await cmd("requests");
  assert.equal(all.find((r) => r.path === "/api/import").body.source_name, "protokoll.md");
  assert.ok(!all.some((r) => r.path.endsWith("/process")));
});

// ---------------------------------------------------------------- glossary and settings

test("glossary: saved, and both versions when it was changed elsewhere", async (page) => {
  await open(page, "#ordlista");
  await page.fill("#gloss", "KB-Whisper\nÅsa <b>Öberg</b>");
  await page.click("#gloss-save");
  await see(page, "main", "Sparat");
  await page.fill("#gloss", "Mitt");
  await cmd("set", { glossary: { text: "Deras", revision: "other", editable: true } });
  await page.click("#gloss-save");
  assert.equal(await page.inputValue("#gloss-theirs"), "Deras");
  await page.click("#gloss-mine");
  await see(page, "main", "Sparat");
  assert.equal((await calls("PUT", "/api/glossary")).at(-1).body.revision, "other");
  await page.fill("#gloss", "x".repeat(101));
  await page.click("#gloss-save");
  await see(page, "main", "högst 100 tecken");
}, { noise: ["409", "422"] });

test("glossary that belongs to another file is only shown", async (page) => {
  await cmd("set", { glossary: { text: "Fast", revision: "x", editable: false } });
  await open(page, "#ordlista");
  await see(page, "#glossary-locked", "--glossary");
  assert.equal(await page.locator("#gloss-save").count(), 0);
});

test("templates: an own one, and back to the built-in with undo", async (page) => {
  await open(page, "#ordlista");
  await page.fill("#tpl-meeting", "Bara beslut");
  await page.click("#tpl-meeting-save");
  await see(page, "main", "Din egen mall används");
  await page.click("#reset-meeting");
  await see(page, "#toast", "inbyggda mallen är tillbaka");
  await eventually(async () => assert.match(await page.inputValue("#tpl-meeting"), /^Executive summary/));
  await page.click("#undo");
  await eventually(async () => assert.equal(await page.inputValue("#tpl-meeting"), "Bara beslut"));
  assert.deepEqual(await page.evaluate(lowContrast), []);
  await shot(page, "glossary");
});

test("settings are saved one by one, locked ones say why", async (page) => {
  await open(page, "#installningar");
  await page.selectOption("#s-language", "sv");
  await see(page, "#s-language-said", "Sparat");
  await page.fill("#s-llm_model_ollama", "gemma3:12b");
  await page.keyboard.press("Tab");
  await see(page, "#s-where", "gemma3:12b");
  await page.click("#fine summary");
  await page.fill("#s-threshold", "0,02");
  await page.fill("#s-beam_size", "99");
  await page.keyboard.press("Tab");
  await see(page, "#fine [role=alert]", "Det värdet går inte att använda");
  assert.equal(await page.inputValue("#s-beam_size"), "99");
  await page.fill("#s-beam_size", "");
  await page.click("#s-keep_raw");
  await see(page, "#s-keep_raw-said", "Sparat");
  const sent = (await calls("PATCH", "/api/settings")).map((r) => r.body);
  assert.deepEqual(sent, [{ language: "sv" }, { llm_model_ollama: "gemma3:12b" }, { threshold: 0.02 }, { beam_size: 99 }, { beam_size: null }, { keep_raw: false }]);
  await see(page, "#s-ollama_url-locked", "mic2md settings set ollama_url");
  await cmd("edit", { id: RELEASE });
  await open(page, "#spela-in");
  await eventually(async () => assert.equal(await page.inputValue("#f-lang"), "sv"));
}, { noise: ["422"] });

test("text goes to a cloud only after a yes", async (page) => {
  await open(page, "#installningar");
  await see(page, "#s-where", "All text stannar på datorn");
  await page.selectOption("#s-backend", "copilot");
  await see(page, "dialog", /lämnar då datorn[^]*Andra program på datorn/);
  await page.click("dialog .pri");
  await eventually(async () => assert.equal(await page.inputValue("#s-backend"), "ollama"));
  assert.equal((await calls("PATCH", "/api/settings")).length, 0);
  await page.selectOption("#s-backend", "claude");
  await page.click("dialog button:has-text('Ja, skicka')");
  await see(page, "#s-where", "Texten lämnar datorn och skickas till Claude");
  await see(page, "#mode", "Claude");
  assert.equal(await page.isVisible("#s-llm_model_ollama"), false);
  await page.selectOption("#s-backend", "ollama"); // back home: no question
  await see(page, "#s-where", "All text stannar på datorn");
  await page.fill("#s-llm_model_ollama", "gpt-oss:120b-cloud");
  await page.keyboard.press("Tab");
  await see(page, "dialog", "Skicka texten till");
  await page.keyboard.press("Escape");
  await eventually(async () => assert.equal(await page.inputValue("#s-llm_model_ollama"), ""));
});

test("settings: problems with what to do, models, language and the key", async (page) => {
  await cmd("set", { status: { problems: [
    { code: "microphone_not_found", message: "m", data: { name: "<b>USB</b>" } },
    { code: "whisper_model_missing", message: "m", data: { language: "sv", model: "large" } },
    { code: "llm_unreachable", message: "m", data: {} },
    { code: "something_new", message: "From the server", data: {} },
  ] } });
  await open(page, "#installningar");
  await see(page, "#problems", /<b>USB<\/b> är inte ansluten[^]*svenska \(large\)[^]*From the server/);
  assert.deepEqual(await page.evaluate(lowContrast), []);
  await shot(page, "settings");
  await page.click("#check-again");
  await see(page, "#toast", "Kontrollerat");
  await page.selectOption("#s-ui_language", "en");
  await see(page, "#view h1", "Settings");
  assert.equal(await focused(page), "s-ui_language");
  await page.click("#rotate");
  await see(page, "dialog", "stop working until they get the new one");
  await page.click("dialog button:has-text('Create a new key')");
  await see(page, "#key-said", "The new key is saved in the file");
});

for (const [computer, other] of [["light", "dark"], ["dark", "light"]]) {
  test(`light or dark by choice, on a ${computer} computer`, async (page) => {
    const COLOURS = { light: "rgb(255, 255, 255)", dark: "rgb(14, 17, 22)" };
    const look = () => page.evaluate(() => [getComputedStyle(document.body).backgroundColor, getComputedStyle(document.documentElement).colorScheme]);
    await open(page, "#installningar");
    assert.equal(await page.inputValue("#s-theme"), ""); // auto
    assert.equal((await look())[0], COLOURS[computer]);

    await page.selectOption("#s-theme", other);
    assert.deepEqual(await look(), [COLOURS[other], other]);
    assert.deepEqual(await page.evaluate(lowContrast), []);
    await shot(page, `theme-${other}`);
    const second = await page.context().newPage();
    await second.goto(page.url());
    await second.waitForSelector("#s-theme");
    assert.equal(await second.inputValue("#s-theme"), other);
    // Before anything of the page's own scripts has run.
    await second.route("**/js/app.js", (route) => route.abort());
    await second.reload();
    assert.equal(await second.evaluate(() => getComputedStyle(document.body).backgroundColor), COLOURS[other]);
    await second.unroute("**/js/app.js");
    await second.reload();
    await second.waitForSelector("#s-theme");

    await page.emulateMedia({ media: "print" });
    assert.deepEqual(await look(), [COLOURS.light, "light"]); // paper is white
    await page.emulateMedia({ media: "screen" });

    await page.selectOption("#s-theme", ""); // the other tab follows
    assert.equal((await look())[0], COLOURS[computer]);
    await eventually(async () => assert.equal(await second.inputValue("#s-theme"), ""));
    await page.emulateMedia({ colorScheme: other }); // and auto follows the computer at once
    assert.equal((await look())[0], COLOURS[other]);
  }, { colorScheme: computer, noise: ["Failed to load resource"] });
}

test("narrow and dark: the pages for changing things", async (page) => {
  const check = async (name) => {
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${name} is too wide`);
    assert.deepEqual(await page.evaluate(lowContrast), [], name);
    await shot(page, `narrow-${name}`);
  };
  await cmd("edit", { id: RELEASE, title: "Långtordutanmellanslag".repeat(8), tags: ["a".repeat(60)] });
  await open(page, `#mote-${RELEASE}`);
  await page.click("#export");
  await check("export");
  await page.keyboard.press("Escape");
  await page.click("#more");
  await check("more");
  await page.click("#do-process");
  await check("process");
  await page.keyboard.press("Escape");
  await page.click("#edit-details");
  await check("details");
  await page.click("#e-cancel");
  for (const hash of ["#importera", "#ordlista", "#installningar"]) {
    await open(page, hash);
    if (hash === "#installningar") await page.click("#fine summary");
    await check(hash.slice(1));
  }
}, { viewport: { width: 380, height: 800 }, colorScheme: "dark" });

/** Let the answer to a call wait; the server has it at once. Returns the function that lets it come. */
async function hold(page, url, method) {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  await page.route(url, async (route) => {
    if (route.request().method() !== method) return route.fallback();
    const response = await route.fetch();
    await gate;
    await route.fulfill({ response });
  });
  return release;
}

test("what is typed for a session that is gone can still be copied", async (page) => {
  await open(page, `#mote-${BUDGET}/original`);
  await page.click("#edit-original");
  await page.fill("#edit-body", "Mina egna ord");
  const { sessions } = { sessions: await Promise.all([RELEASE, SECRET].map((id) => full(id))) };
  await cmd("set", { sessions });
  await page.click("#edit-body-save");
  await see(page, ".editor [role=alert]", "Kopiera din text");
  await page.click("#lang"); // the page is made anew
  await see(page, "h1", "This recording does not exist");
  assert.equal(await page.inputValue("#lost-0"), "Mina egna ord");
  assert.equal(await page.getAttribute("#lost-0", "readonly"), "");
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.click("#lost-copy-0");
  await see(page, "#view", "Copied.");
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), "Mina egna ord");
  await page.click("#view a");
  await see(page, "dialog", "You have unsaved changes");
  await page.click("dialog .pri");
  assert.equal(await page.inputValue("#lost-0"), "Mina egna ord");
  await page.click("#view a");
  await page.click("dialog button:has-text('Discard')");
  await see(page, "h1", "Overview");
  // Several at once, and nothing for what wasn't changed.
  await open(page, `#mote-${RELEASE}`);
  await act(page, "Boka testperiod").getByRole("button", { name: "Edit" }).click();
  await page.fill(".editing textarea", "Min åtgärd");
  await page.click("#edit-details");
  await page.fill("#e-title", "Min titel");
  await page.fill("#e-people", "Bo, Åsa");
  await cmd("set", { sessions: [] });
  await page.click("#lang");
  await see(page, "h1", "Inspelningen finns inte");
  assert.match(await page.inputValue("#lost-0"), /Min åtgärd/);
  assert.match(await page.inputValue("#lost-1"), /Min titel[^]*Bo, Åsa/);
  await page.click("#view a");
  await page.click("dialog button:has-text('Släng')");
  await see(page, "h1", "Översikt");
  await open(page, "#mote-2020-01-01T10-00-00");
  await see(page, "h1", "Inspelningen finns inte");
  assert.equal(await page.locator("#view textarea").count(), 0);
}, { noise: ["404"] });

test("import: leaving while it is sent doesn't send it twice or lose what is typed", async (page) => {
  const go = (hash) => page.evaluate((to) => { location.hash = to; }, hash);
  const sent = () => calls("POST", "/api/import");
  await open(page, "#importera");
  const release = await hold(page, "**/api/import", "POST");
  await page.uncheck("#i-process");
  await page.fill("#i-text", "Den första texten");
  await page.click("#i-send");
  await eventually(async () => assert.equal((await sent()).length, 1));
  await go("#oversikt");
  await see(page, "h1", "Översikt");
  await go("#importera");
  await see(page, "#i-send", "Importerar"); // the same form, which can't be sent or changed now
  assert.equal(await page.inputValue("#i-text"), "Den första texten");
  assert.ok(await page.locator("#importform").evaluate((el) => el.inert));
  await page.evaluate(() => document.getElementById("importform").requestSubmit());
  release();
  await eventually(() => assert.match(page.url(), /#mote-/));
  assert.equal((await sent()).length, 1);
  await go("#importera");
  await page.waitForSelector("#i-text");
  assert.equal(await page.inputValue("#i-text"), "");
  assert.equal(await page.locator("#importform").evaluate((el) => el.inert), false);
});

test("import: a failure that comes when the user has left is told, and the text is there", async (page) => {
  const go = (hash) => page.evaluate((to) => { location.hash = to; }, hash);
  await open(page, "#importera");
  await cmd("fail", { "POST /api/import": { status: 409, code: "disk", delay: 0.5, times: 1 } });
  await page.fill("#i-text", "Min text");
  await page.click("#i-send");
  await go("#oversikt");
  await see(page, "#toast", "Disken är full");
  await go("#importera");
  await page.waitForSelector("#i-text");
  assert.equal(await page.inputValue("#i-text"), "Min text");
  await page.click("#i-send");
  await eventually(() => assert.match(page.url(), /#mote-/));
}, { noise: ["409"] });

test("Cancel and Escape ask before something typed is dropped", async (page) => {
  await open(page, "#atgarder");
  const edit = () => act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  for (const give of [() => page.keyboard.press("Escape"), () => page.click(".editing button:has-text('Avbryt')")]) {
    await edit();
    await page.fill(".editing textarea", "Mina ord");
    await give();
    await see(page, "dialog", "ändringar som inte är sparade");
    await page.keyboard.press("Escape"); // closes the question only
    assert.equal(await page.inputValue(".editing textarea"), "Mina ord");
    await give();
    await page.click("dialog button:has-text('Släng')");
    await page.waitForSelector(".editing", { state: "detached" });
    await see(page, "main", "Boka testperiod med pilotkunderna");
    await edit(); // nothing typed: no question
    await give();
    await page.waitForSelector(".editing", { state: "detached" });
  }
  await open(page, "#importera");
  await page.fill("#i-text", "Lång text");
  await page.click("#i-clear");
  await page.click("dialog .pri");
  assert.equal(await page.inputValue("#i-text"), "Lång text");
  await page.click("#i-clear");
  await page.click("dialog button:has-text('Släng')");
  await see(page, "h1", "Översikt");
  await open(page, "#importera");
  assert.equal(await page.inputValue("#i-text"), "");
  await page.click("#i-clear");
  await see(page, "h1", "Översikt");
});

for (const [locale, shown, typed] of [
  ["sv-SE", ["1200", "0,0005"], { silence_ms: [["1 500", 1500], ["1\u00a0600", 1600], ["1\u202f700", 1700]], threshold: [["0,005", 0.005], ["0.02", 0.02]] }],
  ["en-US", ["1200", "0.0005"], { silence_ms: [["1,500", 1500], ["10,000", 10000], ["1 600", 1600]], threshold: [["0.005", 0.005], ["0,02", 0.02], ["0,005", 0.005]] }],
]) {
  test(`settings: numbers as they are written in ${locale}`, async (page) => {
    await cmd("set", { settings: { silence_ms: 1200, threshold: 0.0005 } });
    await open(page, "#installningar");
    await page.click("#fine summary");
    assert.deepEqual([await page.inputValue("#s-silence_ms"), await page.inputValue("#s-threshold")], shown);
    for (const [name, pairs] of Object.entries(typed)) {
      for (const [text, value] of pairs) {
        await page.fill(`#s-${name}`, text);
        await page.press(`#s-${name}`, "Tab");
        await eventually(async () => assert.equal((await calls("PATCH", "/api/settings")).at(-1)?.body[name], value, text));
        await see(page, `#s-${name}-said`, /./);
      }
    }
    const before = (await calls("PATCH", "/api/settings")).length;
    await page.fill("#s-silence_ms", "1 50");
    await page.press("#s-silence_ms", "Tab");
    await see(page, ".field:has(#s-silence_ms) [role=alert]", /./);
    assert.equal((await calls("PATCH", "/api/settings")).length, before);
  }, { locale });
}

test("search: a title that was hidden or deleted isn't shown again while the new answer comes", async (page) => {
  await open(page, "#sok");
  await page.fill("#q", "testperiod");
  await see(page, ".found", "Releaseplanering");
  await page.click(".found h2 a");
  await page.click("#more");
  await page.click("#do-hide");
  await eventually(() => assert.match(page.url(), /T10-00-00$/));
  await cmd("fail", { "GET /api/search": { delay: 1 } });
  await page.evaluate(() => { location.hash = "#sok"; });
  await see(page, "#q-status", "Söker");
  assert.ok(!(await page.innerText("main")).includes("Releaseplanering"));
});

test("typing while a slow save is on its way is not lost, and counts as unsaved", async (page) => {
  await open(page, `#mote-${RELEASE}/putsad`);
  await page.click("#edit-putsad");
  await page.fill("#edit-body", "Sparat");
  let release = await hold(page, `**/api/sessions/${RELEASE}`, "PATCH");
  await page.click("#edit-body-save");
  await eventually(async () => assert.equal((await full()).body_markdown, "Sparat"));
  await page.click("#lang");
  await page.fill("#edit-body", "Sparat och mer");
  release();
  await wait(300);
  assert.equal(await page.inputValue("#edit-body"), "Sparat och mer");
  await page.click("#menu-overview");
  await see(page, "dialog", "You have unsaved changes");
  await page.click("dialog .pri");
  await page.click("#edit-body-save");
  await see(page, "#panel", "Sparat och mer");
  assert.equal((await full()).body_markdown, "Sparat och mer");
  // The same for the details, and for an action.
  await page.unrouteAll();
  await page.click("#edit-details");
  await page.fill("#e-title", "Ny titel");
  release = await hold(page, `**/api/sessions/${RELEASE}`, "PATCH");
  await page.click("#e-save");
  await eventually(async () => assert.equal((await full()).title, "Ny titel"));
  await page.click("#lang");
  await page.fill("#e-title", "Ny titel igen");
  release();
  await wait(300);
  await page.click("#menu-overview");
  await see(page, "dialog", "ändringar som inte är sparade");
  await page.click("dialog button:has-text('Släng')");
  await page.unrouteAll();
  await open(page, `#mote-${RELEASE}/sammanfattning`);
  await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  await page.fill(".editing textarea", "Boka");
  release = await hold(page, `**/api/sessions/${RELEASE}/actions/*`, "PATCH");
  await page.click(".editing [type=submit]");
  await eventually(async () => assert.equal((await full()).actions[1].text, "Boka"));
  await page.click("#lang");
  await page.locator(".editing textarea").fill("Boka mer");
  release();
  await wait(300);
  assert.equal(await page.inputValue(".editing textarea"), "Boka mer");
  await page.click("#menu-overview");
  await see(page, "dialog", "You have unsaved changes");
});

test("a deletion that fails keeps what is being typed", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  await page.fill(".editing textarea", "Mina ord");
  await cmd("fail", { [`DELETE /api/sessions/${RELEASE}`]: { status: 409, code: "busy" } });
  await page.click("#more");
  await page.click("#do-delete");
  await page.click("dialog button:has-text('Släng')");
  await see(page, "#toast", /./);
  assert.equal(await page.inputValue(".editing textarea"), "Mina ord");
  await page.click("#menu-overview");
  await see(page, "dialog", "ändringar som inte är sparade");
  await page.click("dialog .pri");
  await cmd("fail", {});
  await page.click("#more");
  await page.click("#do-delete");
  await page.click("dialog button:has-text('Släng')");
  await see(page, "h1", "Översikt");
}, { noise: ["409"] });

test("the question before changes are replaced says that a copy is kept, if it is", async (page) => {
  await cmd("edit", { id: RELEASE, summary_edited: true });
  for (const keep_raw of [true, false]) {
    await cmd("set", { settings: { keep_raw } });
    await open(page, `#mote-${RELEASE}`);
    await page.click("#more");
    await page.click("#do-process");
    await page.click("dialog .pri");
    await see(page, "dialog", "Ersätta dina ändringar?");
    await wait(100);
    assert.equal((await page.innerText("dialog")).includes("En kopia av det du skrev"), keep_raw);
    await page.keyboard.press("Escape");
  }
}, { noise: ["409"] });

test("the mark for sensitive recordings has the same name for thoughts and meetings", async (page) => {
  await open(page, "#spela-in");
  await see(page, "#recform", "Känslig inspelning");
  await page.click("#lang");
  await see(page, "#recform", "Sensitive recording");
});

test("both languages have the same texts, and no part takes a name from another", async (page) => {
  await open(page);
  const odd = await page.evaluate(async () => {
    const { STRINGS } = await import("/js/i18n.js");
    const holes = (text) => [...(text ?? "").matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join();
    const names = new Set([...Object.keys(STRINGS.sv), ...Object.keys(STRINGS.en)]);
    const found = [...names].filter((name) => !STRINGS.sv[name] || !STRINGS.en[name] || holes(STRINGS.sv[name]) !== holes(STRINGS.en[name]));
    const parts = await Promise.all(["work", "manage"].map(async (name) => Object.keys((await import(`/js/i18n/${name}.js`)).default.sv)));
    return [...found, ...parts[0].filter((name) => parts[1].includes(name))];
  });
  assert.deepEqual(odd, []);
});

test("narrow and dark: nothing sticks out and the contrast is enough", async (page) => {
  const check = async (name) => {
    await shot(page, `${name}-dark-380`);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${name} is too wide`);
    assert.deepEqual(await page.evaluate(lowContrast), [], name);
  };
  await open(page);
  await see(page, ".line", "Releaseplanering");
  await check("overview");
  for (const tab of ["sammanfattning", "putsad", "original"]) {
    await open(page, `#mote-${RELEASE}/${tab}`);
    await see(page, ".panel", /./);
    await check(`session-${tab}`);
  }
  await open(page, "#spela-in");
  await see(page, "#title-help", "Hämtad");
  await check("form");
  await startRecording(page);
  await emit("line", { id: 1, at: 1, text: "Hej där Erik.", uncertain: ["erik"] });
  await see(page, "#live", "Hej där");
  await emit("note", { at: 1, text: "Fråga Erik" });
  await see(page, "#notes", "Fråga Erik");
  await check("live");
  const top = async (selector) => (await page.locator(selector).boundingBox()).y;
  assert.ok((await top("#note")) < (await top("#live")));
  await cmd("state", { state: "loading", session_id: null });
  await emit("download", { done: 270000000, total: 1080000000 });
  await see(page, "#waiting", "270");
  await check("waiting");
  await cmd("state", { state: "failed", error: "Fel" });
  await see(page, "h1", "avbröts");
  await check("failed");
}, { viewport: { width: 380, height: 800 }, colorScheme: "dark", reducedMotion: "reduce" });

test("light contrast, and the package's own font", async (page) => {
  await cmd("set", { status: { cloud: true, backend: "claude", llm_ok: false, llm_message: "fel" } });
  for (const hash of ["", `#mote-${BUDGET}`, "#spela-in"]) {
    await open(page, hash);
    await see(page, "#mode", "Claude");
    assert.deepEqual(await page.evaluate(lowContrast), [], hash);
  }
  await startRecording(page);
  assert.deepEqual(await page.evaluate(lowContrast), []);
  assert.ok(await page.evaluate(async () => (await document.fonts.load("800 16px Figtree", "Åäöő")).length === 2));
});

/** Runs in the page: visible texts with less than 4.5:1 contrast (3:1 for large ones). */
function lowContrast() {
  const rgb = (text) => text.match(/[\d.]+/g).map(Number);
  const light = (c) => {
    const [r, g, b] = c.slice(0, 3).map((v) => (v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const behind = (el) => {
    for (; el; el = el.parentElement) {
      const c = rgb(getComputedStyle(el).backgroundColor);
      if (c[3] !== 0) return c;
    }
    return [255, 255, 255];
  };
  const bad = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const el = walker.currentNode.parentElement;
    if (!walker.currentNode.data.trim() || !el.checkVisibility() || el.closest(".sr, noscript, option")) continue;
    const style = getComputedStyle(el);
    const [a, b] = [light(rgb(style.color)), light(behind(el))].sort((x, y) => y - x);
    const large = parseFloat(style.fontSize) >= 24 || (parseFloat(style.fontSize) >= 18.7 && style.fontWeight >= 700);
    if ((a + 0.05) / (b + 0.05) < (large ? 3 : 4.5)) bad.push(`${((a + 0.05) / (b + 0.05)).toFixed(2)} ${walker.currentNode.data}`);
  }
  return bad;
}

// ---------------------------------------------------------------- search, actions, timeline

const actionPatches = async (id = RELEASE) => (await cmd("requests")).filter((r) => r.method === "PATCH" && r.path.startsWith(`/api/sessions/${id}/actions/`));
const full = async (id = RELEASE) => (await fetch(`${base}/api/sessions/${id}`)).json();
const act = (page, text) => page.locator(".acts > li", { hasText: text });
/** Change a session on the server, as Obsidian would. */
async function elsewhere(change, id = RELEASE) {
  const { sessions } = { sessions: await Promise.all((await (await fetch(`${base}/api/sessions`)).json()).items.map((item) => full(item.id))) };
  change(sessions.find((s) => s.id === id));
  await cmd("set", { sessions });
}

test("search from any page: hits lead to the place, and the question stays out of the address", async (page) => {
  await open(page, `#mote-${BUDGET}`);
  await page.keyboard.press("/");
  assert.equal(await focused(page), "find");
  await page.keyboard.type("testperiod");
  await page.keyboard.press("Enter");
  await see(page, "#q-status", "1 inspelning");
  assert.equal(await focused(page), "q");
  assert.equal(await page.inputValue("#q"), "testperiod");
  assert.equal(await page.isVisible("#find"), false);
  assert.ok(page.url().endsWith("/#sok"));
  assert.equal(await page.title(), "Sök – mic2md");
  await see(page, ".hits", /Åtgärder och beslut[^]*Originaltext 00:09:20/);
  assert.equal(await page.locator(".hits mark").first().innerText(), "testperiod");
  await shot(page, "search-light");
  await page.click(".hits a:has-text('Putsad text')");
  await see(page, "[aria-selected=true]", "Putsad text");
  assert.match(await page.evaluate(() => document.activeElement.textContent), /Erik tar inloggningsfelet/);
  assert.equal(await page.evaluate(() => String([...CSS.highlights.get("found")][0])), "testperiod");
  await page.goBack();
  await see(page, "#q-status", "1 inspelning");
  assert.match(await page.evaluate(() => document.activeElement.textContent), /Putsad text/); // back where you were
  await page.click(".hits a:has-text('Originaltext')");
  await see(page, ".tr.on", "klart innan testperioden");
  await page.goBack();
  await page.click(".hits a:has-text('Åtgärder')");
  await see(page, ".panel .on", "Boka testperiod");
  const history = await page.evaluate(() => JSON.stringify([history.state, location.href, { ...localStorage }, { ...sessionStorage }]));
  assert.ok(!history.includes("testperiod"));
});

test("search: typing asks once, one question at a time, and old answers are dropped", async (page) => {
  await cmd("fail", { "GET /api/search": { delay: 0.6, q: "b" } });
  await open(page, "#sok");
  await page.locator("#q").pressSequentially("b");
  await eventually(async () => assert.equal((await calls("GET", "/api/search")).length, 1));
  await page.locator("#q").pressSequentially("udget", { delay: 20 });
  await wait(300);
  assert.equal((await calls("GET", "/api/search")).length, 1); // waits for the first
  await see(page, ".found", "Budgetavstämning");
  assert.deepEqual((await calls("GET", "/api/search")).map((r) => r.query.q), ["b", "budget"]);
  await page.fill("#q", "?!");
  await wait(400);
  assert.equal((await calls("GET", "/api/search")).length, 2); // nothing to look for
  assert.equal(await page.locator(".found > li").count(), 0);
  await page.fill("#q", "finnsinte");
  await see(page, "#q-status", "Inga inspelningar matchar");
});

test("search: filters, and sensitive sessions without their text", async (page) => {
  await open(page, "#sok");
  await page.fill("#q", "e");
  await see(page, ".found", "Enskilt samtal");
  await see(page, ".found", "visas bara på inspelningens egen sida");
  assert.ok(!/Lönesamtal|målen/.test(await page.innerText("main")));
  await page.fill("#q-person", "anna");
  await eventually(async () => assert.equal(await page.locator(".found > li").count(), 2));
  await see(page, "#filters summary", "1 valda");
  await page.fill("#q-tag", "budget");
  await eventually(async () => assert.equal(await page.locator(".found > li").count(), 1));
  await page.click("#q-clear");
  await eventually(async () => assert.equal(await page.locator(".found > li").count(), 5));
  await page.selectOption("#q-type", "thoughts");
  await eventually(async () => assert.equal(await page.locator(".found > li").count(), 1));
  await page.selectOption("#q-type", "");
  await page.fill("#q-from", "2026-12-21");
  await eventually(async () => assert.equal(await page.locator(".found > li").count(), 2));
  await page.fill("#q-to", "2026-12-20");
  await see(page, "#filters [role=alert]", "senare än");
});

test("search: progress while indexing, busy, and the shortcut can be turned off", async (page) => {
  await cmd("set", { indexing: { done: 50, total: 2000 } });
  await open(page, "#sok");
  await page.fill("#q", "budget");
  await see(page, "#q-progress", "50 av 2000");
  await cmd("set", { indexing: null });
  await eventually(async () => assert.equal(await page.innerText("#q-progress"), "")); // by itself
  await cmd("fail", { "GET /api/search": { status: 503, code: "busy", times: 2 } });
  await page.fill("#q", "testperiod");
  await see(page, "#q-progress", "upptagen just nu");
  await see(page, ".found", "Releaseplanering");
  assert.equal(await page.innerText("#q-progress"), "");
  await page.uncheck("#q-slash");
  await page.keyboard.press("/");
  assert.equal(await focused(page), "q-slash");
  await page.check("#q-slash");
  await page.keyboard.press("/");
  assert.equal(await focused(page), "q");
}, { noise: ["503"] });

test("actions page: tick, undo, confirm, and the four lists", async (page) => {
  await open(page);
  await page.click("#menu-actions");
  await see(page, "h1", "Åtgärder");
  await see(page, "main", "Rätta inloggningsfelet");
  await see(page, "main", "1 åtgärd. Texten visas bara i inspelningen.");
  assert.ok(!/Höj Eriks|Lönesamtal|Maria/.test(await page.innerText("main")));
  assert.match(await page.innerText("#show-open"), /4/);
  await shot(page, "actions-light");
  const box = act(page, "Rätta inloggningsfelet").locator("input");
  await box.focus();
  await page.keyboard.press("Space");
  await see(page, "#toast", "Åtgärden är klar");
  await eventually(async () => assert.match(await page.innerText("#show-done"), /1/));
  assert.ok(await box.isChecked()); // stays, so that it can be undone
  assert.ok(await box.evaluate((el) => el === document.activeElement));
  await page.click("#undo");
  await see(page, "#toast", "ångrad");
  assert.equal(await box.isChecked(), false);
  assert.ok(await box.evaluate((el) => el === document.activeElement));
  assert.equal((await full()).actions[0].done, false);
  await page.click("#show-unconfirmed");
  await see(page, ".help", "Bekräfta innan");
  await act(page, "Boka testperiod").getByRole("button", { name: "Bekräfta Anna Berg" }).click();
  await see(page, "#toast", "Ägaren är bekräftad");
  assert.equal((await full()).actions[1].owner_confirmed, true);
  await page.click("#show-done");
  await see(page, "main", "Inga klara");
  await page.click("#show-decisions");
  await see(page, "main", "Releasen flyttas till den 14 januari");
  await see(page, "main", "1 beslut. Texten visas bara");
  await page.click("section:has-text('Releaseplanering') .plain a");
  await see(page, ".tr.on", "fjortonde januari");
});

test("quick ticks are sent one after the other, each with the newest revision", async (page) => {
  await cmd("fail", { [`PATCH /api/sessions/${RELEASE}/actions/1`]: { delay: 0.3 } });
  await open(page, "#atgarder");
  await act(page, "Rätta inloggningsfelet").locator("input").click();
  await act(page, "Boka testperiod").locator("input").click();
  await eventually(async () => assert.deepEqual((await full()).actions.map((a) => a.done), [true, true]));
  assert.equal((await actionPatches()).length, 2); // no conflict on the way
});

test("editing an action", async (page) => {
  await open(page, "#atgarder");
  await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  assert.match(await focused(page), /-text$/);
  await page.keyboard.press("Escape");
  assert.match(await focused(page), /-edit$/);
  await page.keyboard.press("Enter");
  const form = page.locator(".editing");
  await form.locator("textarea").fill("  ");
  await form.locator("[type=submit]").click();
  await see(page, ".editing [role=alert]", "Skriv vad som ska göras");
  await form.locator("textarea").fill("Boka testperiod i januari");
  await form.getByLabel("Senast").fill("2020-01-02");
  await page.keyboard.press("Enter");
  await see(page, "main", /Boka testperiod i januari[^]*Anna Berg \(ej bekräftad\), senast 2020-01-02, försenad/);
  const [{ body }] = await actionPatches();
  assert.deepEqual(Object.keys(body).sort(), ["due", "revision", "text"]); // only what was changed
  await page.click("#undo");
  await see(page, "main", "Boka testperiod med pilotkunderna");
  assert.equal((await full()).actions[1].due, "");
});

test("an action changed elsewhere is never overwritten", async (page) => {
  await open(page, "#atgarder");
  await see(page, "main", "Boka testperiod");
  // Another part of the file: the change is made in the new version, with the action's new number.
  await elsewhere((s) => { s.actions = [{ ...s.actions[0], n: 1, text: "Ny först" }, { ...s.actions[0], n: 2 }, { ...s.actions[1], n: 3 }]; });
  await act(page, "Rätta inloggningsfelet").locator("input").click();
  await see(page, "#toast", "Åtgärden är klar");
  assert.deepEqual((await full()).actions.map((a) => a.done), [false, true, false]);
  // The action itself: nothing is changed, and what was typed can be copied.
  await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  await page.fill(".editing textarea", "Min version");
  await elsewhere((s) => { s.actions[2].text = "Boka i mars"; });
  await page.keyboard.press("Enter");
  await see(page, ".editing [role=alert]", "är inte sparat");
  assert.equal(await page.inputValue(".editing textarea"), "Min version");
  assert.equal(await page.isVisible(".editing [type=submit]"), false);
  await see(page, "main", "Boka i mars");
  assert.equal((await full()).actions[2].text, "Boka i mars");
  await page.click(".editing button:has-text('Avbryt')");
  await page.click("dialog button:has-text('Släng')");
  await elsewhere((s) => { s.actions[2].text = "Boka i april"; });
  await act(page, "Boka i mars").locator("input").click();
  await see(page, "main [role=alert]", "ändrats någon annanstans");
  await see(page, "main", "Boka i april");
  assert.equal((await full()).actions[2].done, false);
}, { noise: ["409"] });

test("the session page: actions can be changed there, and typing survives a reload of the data", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await act(page, "Rätta inloggningsfelet").locator("input").click();
  await see(page, "#toast", "Åtgärden är klar");
  await see(page, "#timeline li.k-action", "klart");
  await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  await page.fill(".editing textarea", "Halvskrivet");
  await elsewhere((s) => { s.notes.push({ at: 700, text: "Ny anteckning" }); });
  await page.evaluate((id) => dispatchEvent(new CustomEvent("mic2md:session", { detail: id })), RELEASE);
  await see(page, "#timeline", "Ny anteckning");
  assert.equal(await page.inputValue(".editing textarea"), "Halvskrivet");
  await page.click("#tab-putsad");
  await page.click("#tab-sammanfattning");
  assert.equal(await page.inputValue(".editing textarea"), "Halvskrivet");
  await page.click(".editing [type=submit]");
  await see(page, ".acts", "Halvskrivet");
});

test("an action that is being edited: leaving asks, and a redrawn page keeps it", async (page) => {
  for (const [start, away, title] of [["#atgarder", "#show-done", "Actions"], [`#mote-${RELEASE}`, "#menu-overview", "Overview"]]) {
    await open(page, start);
    await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
    await page.fill(".editing textarea", "Halvskrivet");
    await page.locator(".editing [list]").fill("Bo Ek");
    await page.click("#lang"); // the page is made anew
    await see(page, ".editing", "Owner");
    assert.equal(await page.inputValue(".editing textarea"), "Halvskrivet");
    assert.equal(await page.locator(".editing [list]").inputValue(), "Bo Ek");
    await page.click(away);
    await see(page, "dialog", "You have unsaved changes");
    await page.click("dialog .pri");
    await eventually(() => assert.ok(page.url().endsWith(start)));
    assert.equal(await page.inputValue(".editing textarea"), "Halvskrivet");
    await page.click(away);
    await page.click("dialog button:has-text('Discard')");
    await see(page, "h1", title);
    await page.waitForSelector(".editing", { state: "detached" });
    await page.click("#lang");
  }
  assert.equal((await actionPatches()).length, 0);
  // Opened and left as it is: no question. Changed elsewhere meanwhile: the text can be copied.
  await open(page, "#atgarder");
  await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  await page.click("#show-done");
  await see(page, "main", "Inga klara");
  await page.click("#show-open");
  await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  await page.fill(".editing textarea", "Mitt");
  await elsewhere((s) => { s.actions = []; });
  await page.click("#lang");
  await see(page, ".editing [role=alert]", "not saved");
  assert.equal(await page.inputValue(".editing textarea"), "Mitt");
});

test("marking a session as sensitive takes along what is being typed", async (page) => {
  await cmd("edit", { id: RELEASE, sensitive: true, name_shows_title: true });
  await open(page, `#mote-${RELEASE}`);
  await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
  await page.fill(".editing textarea", "Halvskrivet");
  await cmd("edit", { id: RELEASE, name_shows_title: false });
  await page.click("#hide-name");
  await eventually(() => assert.match(page.url(), /T10-00-00$/));
  await eventually(async () => assert.equal(await page.inputValue(".editing textarea"), "Halvskrivet"));
}, { noise: ["409"] });

test("Copilot: that others on the computer can read the text is told wherever it is sent from", async (page) => {
  await cmd("set", { status: { cloud: true, backend: "copilot", model: "" } });
  const warns = "Andra program på datorn kan läsa texten";
  await open(page, "#spela-in");
  await see(page, "#where", warns);
  await open(page, "#importera");
  await see(page, "#i-where", warns);
  await open(page, `#mote-${RELEASE}`);
  await page.click("#more");
  await page.click("#do-process");
  await see(page, "#step-where", warns);
});

test("an edit made while the job waited is told about, and the next try asks", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await page.click("#more");
  await page.click("#do-process");
  await page.uncheck("#step-actions");
  await page.click("dialog .pri");
  await see(page, "#view", "Bearbetar texten");
  await cmd("edit", { id: RELEASE, summary_edited: true, failed_steps: ["summary"] });
  await cmd("job", { status: "failed", error: { code: "would_replace_edited", message: "x" } });
  await see(page, "#view", "Du ändrade texten eller sammanfattningen medan bearbetningen väntade");
  await page.click("#retry");
  await see(page, "dialog", "Ersätta dina ändringar?");
}, { noise: ["409"] });

test("timeline: a map with the keyboard, and stations lead to the text", async (page) => {
  await open(page, `#mote-${RELEASE}`);
  await page.waitForSelector("#timeline.wide");
  assert.deepEqual(await page.locator("#timeline .tracks span").allInnerTexts(), ["Avsnitt", "Beslut", "Åtgärder", "Anteckningar"]);
  await see(page, "#timeline", "1 utan tid visas inte här");
  assert.equal(await page.locator("#timeline ol a[tabindex='0']").count(), 1);
  await page.focus("#stop-0");
  await page.keyboard.press("End");
  await see(page, ".caption", /00:16:20[^]*Releasen flyttas/);
  await shot(page, "timeline-light");
  await page.keyboard.press("Enter");
  await see(page, ".tr.on", "fjortonde januari");
  assert.ok(await page.locator(".tr.on").evaluate((el) => el === document.activeElement));
  assert.equal(await page.locator("#timeline [aria-current]").count(), 1);
  await page.focus("#tab-original");
  await page.click("#timeline [aria-current]"); // the same address again
  assert.ok(await page.locator(".tr.on").evaluate((el) => el === document.activeElement));
  await page.click("#timeline li.k-section a >> nth=1");
  await see(page, "[aria-selected=true]", "Putsad text");
  await see(page, ".prose .on", "Nytt datum");
  await open(page, "#mote-2026-12-21T16-20-00"); // no times
  await see(page, ".panel", "Sökningen bör");
  assert.equal(await page.isVisible("#timeline"), false);
});

for (const width of [380, 1280]) {
  test(`timeline: 20 stations at ${width} px`, async (page) => {
    await page.setViewportSize({ width, height: 900 });
    await elsewhere((s) => {
      s.notes = Array.from({ length: 16 }, (_, i) => ({ at: 600 + i * 7, text: `Anteckning ${i} med några ord till` }));
    });
    await open(page, `#mote-${RELEASE}`);
    if (width === 380) await page.click("#timeline summary");
    await see(page, "#timeline summary", "20 platser");
    const boxes = await page.locator("#timeline ol a").evaluateAll((els) => els.map((el) => el.getBoundingClientRect()).map(({ x, y, width: w, height: h }) => ({ x, y, w, h })));
    assert.equal(boxes.length, 20);
    for (const [i, a] of boxes.entries()) {
      assert.ok(a.w >= 24 && a.h >= 44);
      for (const b of boxes.slice(i + 1)) assert.ok(a.x + a.w <= b.x + 0.5 || b.x + b.w <= a.x + 0.5 || a.y + a.h <= b.y + 0.5 || b.y + b.h <= a.y + 0.5, "two stations cover each other");
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await shot(page, `timeline-20-${width}`);
  });
}

test("hostile text in search, actions and the timeline is only text", async (page) => {
  const clean = async () => {
    assert.equal(await page.locator("main :is(img, script, b)").count(), 0);
    assert.equal(await page.evaluate(() => window.pwned), undefined);
  };
  await open(page, "#sok");
  await page.fill("#q", "<script>");
  await see(page, ".hits mark", "<script>");
  await clean();
  await page.click(".hits a:has-text('Åtgärder')");
  await see(page, ".panel .on", "<script>");
  await see(page, "#timeline", "<script>");
  await clean();
  await open(page, "#atgarder");
  await see(page, "main", "senast <b>nu</b>");
  await clean();
  await page.locator(".acts > li", { hasText: "<script>" }).getByRole("button", { name: "Redigera" }).click();
  await see(page, ".editing", "Nu står det ”<b>nu</b>”");
  await clean();
  await open(page, "#atgarder/beslut");
  await see(page, "main", "<script>");
  await clean();
});

for (const [width, colorScheme] of [[380, "dark"], [380, "light"], [1280, "dark"], [1280, "light"]]) {
  test(`search, actions and timeline: contrast and width at ${width} px, ${colorScheme}`, async (page) => {
    const check = async (name) => {
      await shot(page, `${name}-${colorScheme}-${width}`);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${name} is too wide`);
      assert.deepEqual(await page.evaluate(lowContrast), [], name);
      const nameless = await page.evaluate(() => [...document.querySelectorAll("#view :is(input, select, textarea, button, a)")]
        .filter((el) => el.checkVisibility() && !el.labels?.length && !el.getAttribute("aria-label") && !el.textContent.trim()).map((el) => el.outerHTML));
      assert.deepEqual(nameless, [], name);
    };
    await open(page, "#sok");
    await page.fill("#q", "e");
    await see(page, ".found", "Releaseplanering");
    await check("sok");
    await open(page, "#atgarder");
    await act(page, "Boka testperiod").getByRole("button", { name: "Redigera" }).click();
    await check("atgarder");
    await open(page, "#atgarder/beslut");
    await see(page, "main", "Releasen flyttas");
    await check("beslut");
    await open(page, `#mote-${RELEASE}`);
    if (width === 380) await page.click("#timeline summary");
    await check("tidslinje");
  }, { viewport: { width, height: 900 }, colorScheme, reducedMotion: "reduce" });
}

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
