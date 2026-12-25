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
    device: 3, tags: ["kund"], sensitive: false, allow_cloud: false,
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
  await see(page, "h1", "Bearbetar inspelningen");
  assert.deepEqual((await calls("POST", "/api/recordings/current/notes")).map((r) => r.body.text), ["Kolla budgeten", "halvskriven"]);
  await see(page, ".steps .running", "Transkriberar de sista orden");
  await cmd("state", { state: "processing" });
  await emit("step", { name: "polish", status: "running", chars: 1234 });
  await see(page, ".steps .running", /Putsar texten[^]*1\s234 tecken/);
  await emit("step", { name: "polish", status: "failed", chars: 1234 });
  await see(page, ".steps .failed", "misslyckades");
  await shot(page, "steps-light");
  await cmd("set", { sessions: [] });
  await cmd("fail", {});
  const { session_id: id } = await (await fetch(`${base}/api/recordings/current`)).json();
  await cmd("state", { state: "done" });
  await eventually(() => assert.ok(page.url().includes(`#mote-${id}`)));
  await eventually(async () => assert.equal(await cmd("streams"), 0));
}, { noise: ["404"] }); // the session itself is not made here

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
  await see(page, "#toast", "Inspelningen är klar");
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
  await emit("error", { message: "Mikrofonen kopplades från" });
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

test("start errors are shown and the form is kept", async (page) => {
  await cmd("fail", { "POST /api/recordings": { status: 422, code: "invalid", message: "Titeln är för lång" } });
  await open(page, "#spela-in");
  await page.fill("#f-title", "Min titel");
  await page.click("#start");
  await see(page, "#recform [role=alert]", "Titeln är för lång");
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
  await open(page, "#mote-finns-inte");
  await see(page, "h1", "Inspelningen finns inte");
}, { noise: ["404"] });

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
  await check("live");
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
