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
  assert.deepEqual(call.body, { steps: ["polish", "tags", "actions", "summary"], allow_cloud: false, cloud_shown: false });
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
    device: "3:USB-mikrofon", tags: ["kund"], sensitive: false, allow_cloud: false, use_llm: true, cloud_shown: false,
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
  await see(page, "#kept", "Den kan inte läggas till härifrån än");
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
  await page.click("#kept-add-0");
  await see(page, "#notes", "två");
  assert.equal(await page.isVisible("#kept"), false);
}, { noise: ["401"] });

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
  await see(page, "#recform [role=alert]", "Det har ändrats om texten lämnar datorn");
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
  const [work, home] = [await box("#work"), await box("#menu-overview")];
  assert.ok(Math.abs(work.y + work.height / 2 - home.y - home.height / 2) < 4); // one row
  await shot(page, "narrow-menu-en");
  await cmd("job", { status: "done" });
  await page.click("#recbtn");
  await page.click("#start");
  await page.waitForSelector("#stage");
  assert.equal(await page.locator("#toast button").count(), 0);
  await page.click("#lang");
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

const patches = async (id = RELEASE) => (await cmd("requests")).filter((r) => r.method === "PATCH" && r.path.startsWith(`/api/sessions/${id}/actions/`));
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
  assert.equal((await patches()).length, 2); // no conflict on the way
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
  const [{ body }] = await patches();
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
