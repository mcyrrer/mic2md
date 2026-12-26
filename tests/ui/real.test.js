// The web UI in Chromium against the real server, engine and pipeline, with a fake microphone,
// Whisper and Ollama (real_server.py):  node tests/ui/real.test.js [name filter]
// Needs Playwright with Chromium. SHOTS=<folder> saves the printed page there. PYTHON=<path> picks the Python; default: the one in .venv, else uv's.
"use strict";
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");
const { chromium } = require("playwright");

const ROOT = path.join(__dirname, "..", "..");
const VENV = path.join(ROOT, ".venv", "bin", "python");
const PYTHON = process.env.PYTHON ? [process.env.PYTHON] : fs.existsSync(VENV) ? [VENV] : ["uv", "run", "python"];
const tests = [];
const test = (name, fn, options = {}) => tests.push({ name, fn, options });

/** Wait until `fn` stops throwing. */
async function eventually(fn, ms = 8000) {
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

/** A server of its own for each test; `tell` steers the fakes. */
async function startServer() {
  const child = spawn(PYTHON[0], [...PYTHON.slice(1), path.join(__dirname, "real_server.py")], { cwd: ROOT });
  const server = { child, stderr: "" };
  child.stderr.on("data", (data) => { server.stderr += data; });
  server.ended = new Promise((resolve) => child.on("close", (code, signal) => resolve(signal ?? code)));
  const lines = readline.createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const next = async () => {
    const { value, done } = await lines.next();
    if (done) throw new Error(`The server has stopped:\n${server.stderr}`);
    return JSON.parse(value);
  };
  Object.assign(server, await next());
  server.tell = async (what, more = {}) => {
    child.stdin.write(`${JSON.stringify({ do: what, ...more })}\n`);
    return (await next()).answer;
  };
  server.say = (text) => server.tell("say", { text });
  server.api = async (url) => (await fetch(server.url + url, { headers: { Authorization: `Bearer ${server.key}` } })).json();
  /** The files of the sessions, without index.md: {name: text}. */
  server.files = () => {
    const found = {};
    const root = path.join(server.output_dir, "transcripts");
    for (const name of fs.existsSync(root) ? fs.readdirSync(root, { recursive: true }) : []) {
      if (name.endsWith(".md")) found[path.basename(name)] = fs.readFileSync(path.join(root, name), "utf8");
    }
    return found;
  };
  return server;
}

async function record(page, server, title = "Testing") {
  await page.goto(`${server.url}/#spela-in`);
  await eventually(async () => assert.equal(await page.inputValue("#f-title"), "Planning 2.4"));
  await page.fill("#f-title", title);
  await page.click("#start");
  await page.waitForSelector("#stage");
  await see(page, "#partial", "Listening");
  await eventually(async () => assert.equal((await server.api("/api/recordings/current")).state, "recording"));
}

test("from the form to the session page", async (page, server) => {
  await page.goto(`${server.url}/#spela-in`);
  await eventually(async () => assert.equal(await page.inputValue("#f-people"), "Anna Berg, Lund, Erik")); // calendar
  await page.fill("#f-title", "Budget Q4");
  await page.selectOption("#f-mic", { label: "USB mic" });
  await page.fill("[role=combobox]", "Q4 Budget");
  await page.click("#start");
  await page.waitForSelector("#stage");
  await see(page, "#stage", "Budget Q4");
  await see(page, "#stage", "q4-budget");
  await see(page, "#recbtn", "Recording");
  await eventually(async () => assert.equal((await server.api("/api/recordings/current")).state, "recording"));

  await server.tell("speak", { text: "Then we begin with the maybe budget." });
  await see(page, "#partial", "Then we begin…");
  await server.tell("pause");
  await see(page, "#live", /Then we begin with the maybe[^]*budget\./);
  assert.equal(await page.locator("#live .unsure").count(), 1);
  await eventually(async () => assert.ok(await page.locator("#bars i").last().getAttribute("style")));
  await page.fill("#note", "Ask Erik");
  await page.keyboard.press("Enter");
  await see(page, "#notes", "Ask Erik");
  await server.tell("speak", { text: "And the last words." });
  await page.fill("#note", "half written");
  await page.click("#stop");

  await see(page, "#view h1", "Budget Q4");
  await eventually(() => assert.match(page.url(), /#mote-\d{4}/));
  await see(page, "#panel", "The summary.");
  await see(page, "#panel", /Call Bo[^]*Anna \(not confirmed\)/);
  await page.click("#tab-original");
  await see(page, "#panel", "And the last words.");
  await page.click("#tab-anteckningar");
  await see(page, "#panel", /Ask Erik[^]*half written/);
  await page.click("#tab-putsad");
  await see(page, "#panel", "The polished text.");
  await see(page, "#view", "q4-budget");
  const files = server.files();
  assert.equal(Object.keys(files).length, 2); // with the original
  const text = Object.entries(files).find(([name]) => !name.endsWith(".raw.md"))[1];
  assert.match(text, /^user_tags: \[q4-budget\]$/m);
  assert.match(text, /^participants: Anna Berg, Lund, Erik$/m);
  await page.goto(`${server.url}/#oversikt`);
  await see(page, ".line", "Budget Q4");
});

test("a failed step says why and can be run again", async (page, server) => {
  await server.tell("ollama", { mode: "fail" });
  await record(page, server);
  await server.say("Some words.");
  await see(page, "#live", "Some words.");
  await page.click("#stop");
  await see(page, "#view .note", "answered with an error");
  assert.ok(!(await page.innerText("#view .note")).includes("secret"));
  await server.tell("ollama", { mode: "ok" });
  await page.click("#retry");
  await eventually(async () => assert.equal(await page.locator("#retry").count(), 0));
  await page.click("#tab-sammanfattning");
  await see(page, "#panel", "The summary.");
});

test("reload and a closed tab don't stop the recording; two tabs show the same", async (page, server) => {
  await record(page, server);
  await server.say("First sentence.");
  await see(page, "#live", "First sentence.");
  await page.reload();
  await see(page, "#live", "First sentence.");
  const other = await page.context().newPage();
  await other.goto(`${server.url}/#spela-in`);
  await see(other, "#live", "First sentence.");
  await page.fill("#note", "from the first tab");
  await page.keyboard.press("Enter");
  await see(other, "#notes", "from the first tab");
  await page.goto("about:blank");
  await server.say("Second sentence.");
  await see(other, "#live", "Second sentence.");
  await page.goto(`${server.url}/#spela-in`);
  await see(page, "#live", /First sentence\.[^]*Second sentence\./);
  assert.equal(await page.locator("#live .ts").count(), 2);
  assert.equal(await page.locator("#notes .tr").count(), 1);
  await other.click("#stop");
  await see(other, "#panel", "The summary.");
  await see(page, "#panel", "The summary.");
});

test("a slow model: nothing looks like a recording, and the start can be cancelled", async (page, server) => {
  await server.tell("loaded", { on: false });
  await page.goto(`${server.url}/#spela-in`);
  await page.click("#start");
  await see(page, "h1", "the recording hasn't started");
  await see(page, "#waiting", "Loading speech recognition");
  assert.equal(await page.locator("#stage").count(), 0);
  await page.click("#cancel");
  await see(page, "h1", "Cancelling");
  await server.tell("loaded", { on: true });
  await see(page, "#recform [role=alert]", "Nothing was recorded");
  assert.deepEqual(server.files(), {});
  assert.ok(!server.stderr.includes("microphone"), server.stderr);
  await page.click("#start");
  await page.waitForSelector("#stage");
  await eventually(() => assert.ok(server.stderr.includes("The microphone is on")));
});

test("back-to-back meetings: the next one is recorded while the first is processed", async (page, server) => {
  await server.tell("ollama", { mode: "hang" });
  await record(page, server, "First meeting");
  await server.say("One.");
  await see(page, "#live", "One.");
  await page.click("#stop");
  await see(page, "#job .running", "Polishing the text");
  await record(page, server, "Second meeting");
  await server.say("Two.");
  await see(page, "#live", "Two.");
  await page.click("#stop");
  await see(page, "#view h1", "Second meeting");
  await see(page, "#job", "Waiting for another recording");
  await page.click("#cancel-job");
  await see(page, "#view .note", "Processing was cancelled");
  await server.tell("ollama", { mode: "ok" });
  await page.click("#retry");
  await see(page, "#panel", "The summary.");
  await page.goto(`${server.url}/#oversikt`);
  await see(page, ".line", "First meeting");
  await eventually(async () => assert.equal((await page.innerText(".line")).includes("Processing"), false));
});

test("a hidden tab that comes back shows the recording of now", async (page, server) => {
  await page.addInitScript(() => {
    let hidden = false;
    Object.defineProperty(document, "hidden", { get: () => hidden });
    window.hide = (value) => { hidden = value; document.dispatchEvent(new Event("visibilitychange")); };
  });
  const call = (url, body = {}) => fetch(server.url + url, { method: "POST", body: JSON.stringify(body),
    headers: { Authorization: `Bearer ${server.key}`, "Content-Type": "application/json" } });
  const state = (name) => eventually(async () => assert.equal((await server.api("/api/recordings/current")).state, name));
  await page.goto(`${server.url}/#oversikt`);
  await page.reload(); // the script above runs
  await call("/api/recordings", { title: "Meeting A", tags: ["aa"], sensitive: true, cloud_shown: false, use_llm: false });
  await state("recording");
  await page.goto(`${server.url}/#spela-in`);
  await see(page, "#stage", /Sensitive, neutral title in lists\s+aa/);
  await page.fill("#note", "draft for A");
  await page.evaluate(() => window.hide(true));
  await call("/api/recordings/current/stop");
  await state("done");
  await call("/api/recordings", { title: "Meeting B", cloud_shown: false });
  await state("recording");
  await page.evaluate(() => window.hide(false));
  await see(page, "#stage h1", "Meeting B");
  assert.ok(!(await page.innerText("#stage")).includes("Sensitive"));
  await see(page, "#stop", "Stop and summarize");
  assert.equal(await page.inputValue("#kept textarea"), "draft for A");
  assert.equal(await page.inputValue("#note"), "");
  const box = await page.locator("#kept").boundingBox();
  assert.ok(box.y + box.height <= (await page.locator("#stage").boundingBox()).y); // not covered
});

test("a recording that a crash cut off can be processed from its page", async (page, server) => {
  await record(page, server);
  await server.say("Before the crash.");
  await see(page, "#live", "Before the crash.");
  const [text] = Object.values(server.files());
  const name = "2026-01-02T10-00-00";
  fs.writeFileSync(path.join(server.output_dir, "transcripts", `${name}.md`), text);
  await page.goto(`${server.url}/#mote-${name}`);
  await see(page, "#view .note", "has not been processed yet");
  await page.click("#retry");
  await see(page, "#panel", "The summary.");
  assert.equal(await page.locator("#retry").count(), 0);
});

test("a microphone that comes back, and a sentence that failed", async (page, server) => {
  await record(page, server);
  await server.tell("unplug");
  await see(page, "#view", "Trying to open it again");
  await server.tell("whisper", { broken: true });
  await eventually(async () => assert.ok(!(await page.innerText("#view")).includes("Trying to open")));
  await server.say("Lost words.");
  await see(page, "#view", "1 sentence could not be transcribed");
  await server.tell("whisper", { broken: false });
  await server.say("Found words.");
  await see(page, "#live", "words.");
  await page.click("#stop");
  await see(page, "#view h1", "Testing");
});

test("nothing said gives a message and no file", async (page, server) => {
  await record(page, server);
  await page.click("#stop");
  await see(page, "#recform [role=alert]", "No speech was heard");
  assert.deepEqual(server.files(), {});
});

test("sensitive text needs a yes when the model turns out to be in the cloud", async (page, server) => {
  await page.goto(`${server.url}/#spela-in`);
  await see(page, "#mode", "stays on");
  await page.check("#f-sensitive");
  await server.tell("ollama", { remote_host: "https://ollama.com" });
  await page.click("#start");
  await see(page, "#recform [role=alert]", "has changed");
  await see(page, "#mode.cloud", "loud");
  await page.click("#start");
  await page.click("dialog button[value=plain]");
  await page.waitForSelector("#stage");
  await eventually(async () => assert.equal((await server.api("/api/recordings/current")).state, "recording"));
  await server.say("Between us.");
  await see(page, "#live", "Between us.");
  await page.click("#stop");
  await see(page, "#panel", "Between us.");
  assert.deepEqual(await server.tell("prompts"), []);
}, { noise: ["409"] });

test("a lost microphone keeps the text", async (page, server) => {
  await record(page, server);
  await server.say("Before it broke.");
  await see(page, "#live", "Before it broke.");
  await server.tell("unplug", { gone: true });
  await eventually(() => see(page, "h1", "was interrupted"), 20000);
  await see(page, "#view", "Is it connected?");
  await page.click("text=Open what was saved");
  await see(page, "#panel", "Before it broke.");
  await see(page, "#view", "Try again");
});

/** Import a text on its page; resolves to the session as the API gives it. */
async function importText(page, server, text, { title = "", sensitive = false, process = false } = {}) {
  await page.goto(`${server.url}/#importera`);
  await page.fill("#i-text", text);
  await page.fill("#i-title", title);
  await page.setChecked("#i-sensitive", sensitive);
  await page.setChecked("#i-process", process);
  await page.click("#i-send");
  await eventually(() => assert.match(page.url(), /#mote-\d{4}/));
  await page.waitForSelector("#edit-details");
  return server.api(`/api/sessions/${page.url().split("#mote-")[1]}`);
}
const HOSTILE = "<img src=x onerror=window.hacked=1><script>window.hacked=1</script>";

test("import, change, mark as sensitive, delete and undo", async (page, server) => {
  const session = await importText(page, server, `---\ndate: 2026-11-03T09:30:00\nlanguage: sv\ntags: [arkiv]\n---\n\nVi sågs. ${HOSTILE}\n\n[00:01:10] Klart.\n`, { title: `Möte ${HOSTILE}` });
  assert.deepEqual([session.started.slice(0, 16), session.language, session.tags], ["2026-11-03T09:30", "sv", ["arkiv"]]);
  await see(page, "#view h1", HOSTILE);
  await page.click("#edit-details");
  await page.fill("#e-title", "Lönesamtal med Erik");
  await page.fill("#e-people", "Erik Lund, Åsa Öberg");
  await page.click("#e-save");
  await see(page, "#view h1", "Lönesamtal med Erik");

  // The file is changed in another program while the text is edited here.
  await page.click("#tab-original");
  await page.click("#edit-original");
  const mine = "Vi sågs igen.\n\n[00:01:10] Allt klart.";
  await page.fill("#edit-body", mine);
  const name = Object.keys(server.files()).find((file) => !file.endsWith(".raw.md"));
  const month = path.join(server.output_dir, "transcripts", "meeting", "2026-11");
  fs.writeFileSync(path.join(month, name), server.files()[name].replace("Klart.", "Ändrat i Obsidian."));
  await page.click("#edit-body-save");
  await see(page, "#edit-body-clash", "ändrats någon annanstans");
  assert.match(await page.inputValue("#edit-body-theirs"), /Ändrat i Obsidian/);
  assert.equal(await page.inputValue("#edit-body"), mine);
  await page.click("#edit-body-mine");
  await see(page, "#panel", "Allt klart.");
  assert.match(server.files()[name], /Allt klart\./);

  await page.click("#more");
  await page.click("#do-hide");
  await eventually(() => assert.match(page.url(), /#mote-2026-11-03T09-30-00(\/|$)/));
  await see(page, "#view h1", "Lönesamtal med Erik");
  assert.ok(!Object.keys(server.files()).join().includes("mote-"));
  await page.goto(`${server.url}/#oversikt`);
  await see(page, ".line", "Enskilt samtal");
  assert.ok(!(await page.innerText("body")).includes("Lönesamtal"));

  await page.click(".line a");
  await page.click("#more");
  await page.click("#do-delete");
  await see(page, "#deleted", "Enskilt samtal");
  assert.equal(Object.keys(server.files()).length, 0);
  await page.click("#deleted button");
  await see(page, ".line", "Enskilt samtal");
  assert.ok(Object.values(server.files()).some((text) => text.includes("Allt klart.")));
  assert.equal(await page.evaluate(() => window.hacked), undefined);
}, { locale: "sv-SE", noise: ["409"] });

test("import and process, change the summary, and process again over it", async (page, server) => {
  await importText(page, server, "We met and talked about the budget.", { title: "Budget", process: true });
  await see(page, "#panel", "The summary.");
  await page.click("#edit-sammanfattning");
  await page.fill("#edit-summary", "My own words.");
  await page.click("#edit-summary-save");
  await see(page, "#panel", "My own words.");
  await see(page, "#panel", "Call Bo"); // the actions are still there
  await page.click("#more");
  await page.click("#do-process");
  await page.uncheck("#step-actions");
  await see(page, "dialog", "You have changed this text");
  await page.click("dialog .pri");
  await page.click("dialog button:has-text('Replace my changes')");
  await see(page, "#panel", "The summary.");
  // Replaced in the session, but a copy of it is kept beside it.
  const holding = Object.entries(server.files()).filter(([, text]) => text.includes("My own words.")).map(([name]) => name);
  assert.equal(holding.length, 1);
  assert.match(holding[0], /\.raw\.\d+\.md$/);
}, { noise: ["409"] });

test("exports: Markdown, Word and the printed page", async (page, server) => {
  const wide = "| # | Fråga | Ansvarig |\n|---|:---|---:|\n| 1 | Ska pilotkunderna få kunddokumentationssystemet tidigare, och i så fall med vilken support? | Anna Berg |";
  await importText(page, server, `## Öppna frågor\n\n${wide}\n\n${HOSTILE}\n\n${"Ett längre stycke om releasen. ".repeat(400)}`, { title: "Export: å/ä", sensitive: true });
  await page.click("#export");
  await see(page, "#x-warning", "skyddas inte längre");
  for (const kind of ["md", "docx"]) {
    if (kind !== "md") await page.click("#export");
    const [download] = await Promise.all([page.waitForEvent("download"), page.click(`#x-${kind}`)]);
    assert.match(download.suggestedFilename(), new RegExp(`^[^/:]+\\.${kind}$`));
    assert.ok(!download.suggestedFilename().includes("Export")); // sensitive
    const data = fs.readFileSync(await download.path());
    if (kind === "md") assert.match(String(data), /# Export: å\/ä[^]*Öppna frågor/);
    else assert.equal(data.subarray(0, 2).toString(), "PK");
  }
  await page.evaluate(() => { window.print = () => { window.printed = document.title; }; });
  await page.click("#export");
  await page.click("#x-print");
  await eventually(async () => assert.ok(await page.evaluate(() => window.printed)));
  assert.ok(!(await page.evaluate(() => window.printed)).includes("Export"));
  await page.emulateMedia({ media: "print" });
  const printed = await page.innerText("body");
  assert.match(printed, /Export: å\/ä[^]*Öppna frågor[^]*Ansvarig/);
  assert.ok(!printed.includes("Inställningar") && !printed.includes("Redigera"));
  const cells = await page.locator("#print td").evaluateAll((all) => all.map((td) => td.getBoundingClientRect().width));
  assert.ok(cells[0] < cells[1] && cells[2] > 40, String(cells));
  const pdf = await page.pdf(process.env.SHOTS ? { path: path.join(process.env.SHOTS, "print.pdf") } : {});
  assert.ok((String(pdf).match(/\/Type \/Page\b/g) ?? []).length >= 2); // the long text goes on
  assert.equal(await page.evaluate(() => window.hacked), undefined);
}, { locale: "sv-SE" });

test("settings, the glossary, templates and a new key reach the files", async (page, server) => {
  const file = (name) => path.join(server.config_dir, name);
  await page.goto(`${server.url}/#installningar`);
  await see(page, "#s-ollama_url-locked", "Decided by an option");
  await page.selectOption("#s-type", "thoughts");
  await see(page, "#s-type-said", "Saved");
  await page.uncheck("#s-keep_raw");
  await see(page, "#s-keep_raw-said", "Saved");
  const saved = JSON.parse(fs.readFileSync(file("settings.json"), "utf8"));
  assert.deepEqual([saved.type, saved.keep_raw], ["thoughts", false]);
  await page.click("#rotate");
  await page.click("dialog button:has-text('Create a new key')");
  await see(page, "#key-said", "saved in the file");
  const old = server.key;
  server.key = fs.readFileSync(file("api-key"), "utf8").trim();
  assert.notEqual(server.key, old);

  await page.goto(`${server.url}/#spela-in`); // still signed in
  await eventually(async () => assert.equal(await page.inputValue("#f-type"), "thoughts"));
  await page.goto(`${server.url}/#ordlista`);
  await page.fill("#gloss", "Åsa Öberg\nKB-Whisper");
  await page.click("#gloss-save");
  await see(page, "main", "Saved.");
  assert.equal(fs.readFileSync(path.join(server.output_dir, "glossary.txt"), "utf8").trim(), "Åsa Öberg\nKB-Whisper");
  await page.fill("#tpl-meeting", "Only decisions");
  await page.click("#tpl-meeting-save");
  await see(page, "main", "Your own template is used");
  assert.equal((await server.api("/api/templates/meeting")).builtin, false);
  await page.click("#reset-meeting");
  await see(page, "#toast", "built-in template is back");
  assert.equal((await server.api("/api/templates/meeting")).builtin, true);
});

test("Ctrl+C in the terminal saves the recording first", async (page, server) => {
  await record(page, server);
  await server.say("A whole sentence.");
  await see(page, "#live", "A whole sentence.");
  await server.tell("speak", { text: "Half a sentence" });
  server.child.kill("SIGINT");
  assert.equal(await server.ended, 0);
  const [[name, text], ...more] = Object.entries(server.files());
  assert.deepEqual(more, []);
  assert.match(text, /A whole sentence\.[^]*Half a sentence/);
  assert.match(text, /^duration: /m);
  assert.match(text, /^failed: polish, tags, actions, summary$/m);
  assert.ok(server.stderr.includes("Saving the recording"), server.stderr);
  assert.ok(server.stderr.includes(`Saved as ${name.replace(".md", "")}`), server.stderr);
  assert.ok(!server.stderr.includes("Traceback"), server.stderr);
}, { noise: ["ERR_CONNECTION_REFUSED", "ERR_INCOMPLETE", "ERR_EMPTY_RESPONSE", "ERR_CONNECTION_RESET"] });

const PWNED = '<img src=x onerror="window.pwned=1"><script>window.pwned=1</script>';

/** Session files in the output folder, as `mic2md` writes them. Gives the path of the first. */
function writeSessions(server) {
  const folder = path.join(server.output_dir, "transcripts", "meeting", "2026-12");
  fs.mkdirSync(folder, { recursive: true });
  const write = (name, text) => fs.writeFileSync(path.join(folder, name), text);
  const front = (name, more) => `---\ndate: ${name.slice(0, 10)} ${name.slice(11, 19).replaceAll("-", ":")}\nlanguage: sv\ntype: meeting\nllm_model: x\nduration: 00:40:00\n${more}---\n\n`;
  const release = "2026-12-22T10-00-00-release";
  write(`${release}.md`, `${front(release, "meeting: Releaseplanering\nparticipants: Anna Berg, Erik Lund\n")}<!-- mic2md:actions -->
## Åtgärder

- [ ] Rätta inloggningen (owner: Erik Lund; due: 2027-01-08; at: 00:09:20)
- [ ] Boka testperiod (owner: Anna Berg?; at: 00:16:30)
- [ ] ${PWNED} (at: 00:20:00)

## Beslut

- Releasen flyttas (at: 00:16:20)
<!-- /mic2md:actions -->

## Inloggningen (00:03:15)

Många ärenden om inloggningen i går.

## Nytt datum (00:16:20)

Vi flyttar releasen av mjölkappen till januari.

<!-- mic2md:notes -->
## Anteckningar

- **00:10:00** Fråga supporten om räksmörgåsen
<!-- /mic2md:notes -->
`);
  write(`${release}.raw.md`, "[00:03:20] Många ärenden om inloggningen.\n\n[00:09:20] Erik du tar felet.\n\n[00:16:20] Då flyttar vi.\n");
  const secret = "2026-12-18T13-00-00";
  write(`${secret}.md`, `${front(secret, "meeting: Lönesamtal\nsensitive: true\n")}<!-- mic2md:actions -->\n## Åtgärder\n\n- [ ] Höja lönen (at: 00:01:00)\n<!-- /mic2md:actions -->\n\nOm räksmörgåsen.\n`);
  return path.join(folder, `${release}.md`);
}

test("search in real files leads to the place, and hides sensitive text", async (page, server) => {
  writeSessions(server);
  await page.goto(`${server.url}/#oversikt`);
  await page.reload();
  await see(page, ".line", "Releaseplanering");
  await page.keyboard.press("/");
  await page.keyboard.type("räksm");
  await page.keyboard.press("Enter");
  await see(page, "#q-status", "2 recordings");
  await see(page, ".found", /Note 00:10:00[^]*räksmörgåsen/);
  await see(page, ".found", "only shown on the recording's own page");
  assert.ok(!(await page.innerText("main")).includes("Lönesamtal"));
  await page.fill("#q", "MJÖLK");
  await see(page, "#q-status", "1 recording");
  await page.click(".hits a");
  await see(page, "[aria-selected=true]", "Polished text");
  await see(page, ".panel .on", "Vi flyttar releasen av mjölkappen");
  await page.goBack();
  await page.fill("#q", "ink erik"); // the beginning of words
  await see(page, "#q-status", "No recordings");
  await page.fill("#q", "rätta");
  await page.click(".hits a:has-text('Actions')");
  await see(page, ".panel .on", "Rätta inloggningen");
  assert.ok(!page.url().toLowerCase().includes("r%c3%a4tta"));
});

test("actions are changed in the file, and never over someone else's change", async (page, server) => {
  const file = writeSessions(server);
  const text = () => fs.readFileSync(file, "utf8");
  const act = (what) => page.locator(".acts > li", { hasText: what });
  await page.goto(`${server.url}/#atgarder`);
  await see(page, "main", "Rätta inloggningen");
  await see(page, "main", "<script>window.pwned=1</script>");
  assert.equal(await page.locator("main :is(img, script)").count(), 0);
  assert.ok(!/Höja|Lönesamtal/.test(await page.innerText("main")));
  const before = text();
  await act("Rätta inloggningen").locator("input").click();
  await see(page, "#toast", "The action is done");
  assert.equal(text(), before.replace("[ ] Rätta", "[x] Rätta"));
  await page.click("#undo");
  await see(page, "#toast", "undone");
  assert.equal(text(), before);
  await act("Boka testperiod").getByRole("button", { name: "Confirm Anna Berg" }).click();
  await eventually(() => assert.match(text(), /owner: Anna Berg;/));
  // Another line is new, as if written in Obsidian: the tick lands on the right one.
  fs.writeFileSync(file, text().replace("- [ ] Rätta", "- [ ] Skriven i Obsidian\n- [ ] Rätta"));
  await act("Boka testperiod").getByRole("button", { name: "Edit" }).click();
  await page.fill(".editing textarea", "Boka testperioden");
  await page.locator(".editing").getByLabel("Due").fill("2027-02-01");
  await page.keyboard.press("Enter");
  await eventually(() => assert.match(text(), /- \[ \] Boka testperioden \(owner: Anna Berg; due: 2027-02-01; at: 00:16:30\)/));
  assert.ok(text().includes("Skriven i Obsidian"));
  // The same line: nothing is written.
  const theirs = text().replace("Rätta inloggningen (", "Rätta allt (");
  fs.writeFileSync(file, theirs);
  await act("Rätta inloggningen").locator("input").click();
  await see(page, "main [role=alert]", "changed somewhere else");
  await see(page, "main", "Rätta allt");
  assert.equal(text(), theirs);
}, { noise: ["409"] });

test("the timeline of a real session", async (page, server) => {
  writeSessions(server);
  await page.goto(`${server.url}/#mote-2026-12-22T10-00-00-release`);
  await see(page, "#timeline summary", "7 places");
  await page.focus("#stop-0");
  await page.keyboard.press("ArrowRight");
  await see(page, ".caption", "Rätta inloggningen");
  await page.keyboard.press("Enter");
  await see(page, ".tr.on", "Erik du tar felet");
  await page.click("#timeline li.k-section a >> nth=1");
  await see(page, ".prose .on", "Nytt datum");
});

test("a yes to the cloud is for the service that was named, wherever it is given", async (page, server) => {
  const call = async (method, url, body) => (await fetch(server.url + url, { method, headers: { Authorization: `Bearer ${server.key}`, "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
  const choose = async (backend) => assert.equal((await call("PATCH", "/api/settings", { backend })).backend, backend);
  const session = await importText(page, server, "Not for others.", { title: "Secret", sensitive: true });
  const refused = "Where the text goes has changed";

  await choose("claude");
  await page.reload();
  await see(page, "#mode", "Claude");
  await page.click("#retry"); // a session page
  await see(page, "dialog", "Claude");
  await choose("copilot");
  await page.click("dialog button[value=yes]");
  await see(page, "#view", refused);
  await see(page, "#mode", "Copilot");

  await page.click("#more"); // "Process again"
  await page.click("#do-process");
  await see(page, "#step-where", "Copilot");
  await page.click("dialog .pri");
  await see(page, "[aria-labelledby=consent-title]", "Copilot");
  await choose("claude");
  await page.click("dialog button[value=yes]");
  await see(page, "#view", refused);
  await see(page, "#mode", "Claude");

  await page.goto(`${server.url}/#spela-in`); // the recording form
  await page.check("#f-sensitive");
  await see(page, "#where", "Claude");
  await page.click("#start");
  await see(page, "dialog", "Claude");
  await choose("copilot");
  await page.click("dialog button[value=yes]");
  await see(page, "#recform [role=alert]", refused);
  await page.uncheck("#f-sensitive"); // also when nobody is asked
  await see(page, "#where", "Copilot");
  await choose("claude");
  await page.click("#start");
  await see(page, "#recform [role=alert]", refused);

  await page.goto(`${server.url}/#importera`); // the import: the text is saved, but not sent
  await see(page, "#i-where", "Claude");
  await page.fill("#i-text", "Another text.");
  await choose("copilot");
  await page.click("#i-send");
  await see(page, "#toast", refused);
  assert.deepEqual((await server.api("/api/jobs")).items, []);
  assert.equal((await server.api("/api/recordings/current")).state, "idle");
  assert.equal((await server.api(`/api/sessions/${session.id}`)).job, null);
}, { noise: ["409"] });

const TABS = ["sammanfattning", "putsad", "original", "anteckningar"];

/** One session in each state that a page can meet: {name: [id, the tabs with an edit button]}. */
function writeStates(server) {
  const folder = path.join(server.output_dir, "transcripts", "meeting", "2026-11");
  fs.mkdirSync(folder, { recursive: true });
  const raw = "[00:00:05] We talked about the maybe(?) budget.\n";
  const note = "\n<!-- mic2md:notes -->\n## Notes\n\n- **00:00:07** Ask Erik\n<!-- /mic2md:notes -->\n";
  const summary = "<!-- mic2md:summary -->\nThe short version.\n<!-- /mic2md:summary -->\n\n";
  const actions = "<!-- mic2md:actions -->\n## Actions\n\n- [ ] Call Bo (owner: Anna?; at: 00:00:05)\n<!-- /mic2md:actions -->\n\n";
  const polished = "# Budget\n\n## Money (00:00:05)\n\nWe talked about the budget.\n";
  const all = {
    polished: ["llm_model: x\n", `${summary}${actions}${polished}${note}`, raw, ["sammanfattning", "putsad"]],
    "polished, nothing more": ["llm_model: x\n", polished, null, ["sammanfattning", "putsad"]],
    unpolished: ["", `${raw}\n[00:00:07] NOTE: Ask Erik\n`, null, ["sammanfattning", "original"]],
    "unpolished with a summary": ["", `${summary}${raw}${note}`, null, ["sammanfattning", "original"]],
    "no text": ["", "", null, ["sammanfattning"]],
    "only a note": ["", note, null, ["sammanfattning"]],
    "polished to nothing": ["llm_model: x\n", "", null, ["sammanfattning", "putsad"]],
    sensitive: ["sensitive: true\nllm_model: x\n", `${summary}${actions}${polished}${note}`, raw, ["sammanfattning", "putsad"]],
    "sensitive, unpolished": ["sensitive: true\n", `${raw}${note}`, null, ["sammanfattning", "original"]],
    "all steps failed": ["failed: polish, tags, actions, summary\n", `${raw}${note}`, null, ["sammanfattning", "original"]],
    "last steps failed": ["llm_model: x\nfailed: actions, summary\n", `${polished}${note}`, raw, ["sammanfattning", "putsad"]],
    "missing sentences": ["", `${raw}[00:00:09] (not transcribed, 4 s)\n`, null, ["sammanfattning", "original"]],
  };
  return Object.fromEntries(Object.entries(all).map(([name, [front, body, original, editable]], i) => {
    const id = `2026-11-${String(i + 1).padStart(2, "0")}T10-00-00`;
    fs.writeFileSync(path.join(folder, `${id}.md`), `---\ndate: ${id.slice(0, 10)} 10:00:00\nlanguage: en\ntype: meeting\nmeeting: M${i}\nduration: 00:10:00\n${front}---\n\n${body}`);
    if (original) fs.writeFileSync(path.join(folder, `${id}.raw.md`), original);
    return [name, [id, editable]];
  }));
}

/** Every tab of a session: chosen on the page, by its address, and after a reload. */
async function everyTab(page, server, name, id, editable) {
  const right = async (tab, how) => {
    await see(page, `#tab-${tab}[aria-selected=true]`, /./);
    await eventually(async () => assert.notEqual((await page.innerText("#panel")).trim(), "", `${name}, ${tab}, ${how}: empty`));
    const buttons = await page.locator("#panel .edit-text button").evaluateAll((all) => all.map((el) => el.id));
    assert.deepEqual(buttons, editable.includes(tab) ? [`edit-${tab}`] : [], `${name}, ${tab}, ${how}`);
  };
  await page.goto(`${server.url}/#oversikt`);
  await page.goto(`${server.url}/#mote-${id}`);
  await page.waitForSelector("#panel");
  for (const tab of [...TABS, ...TABS.toReversed()]) {
    await page.click(`#tab-${tab}`);
    await right(tab, "clicked");
  }
  for (const tab of TABS) {
    await page.goto(`${server.url}/#mote-${id}/${tab}`);
    await page.reload();
    await page.waitForSelector("#panel");
    await right(tab, "reloaded");
  }
  for (const tab of editable) { // the editor opens and closes
    await page.click(`#tab-${tab}`);
    await page.click(`#edit-${tab}`);
    await page.waitForSelector(".editor textarea");
    await page.click(".editor button:has-text('Cancel')");
    await right(tab, "edited");
  }
}

test("every tab of every kind of session opens", async (page, server) => {
  for (const [name, [id, editable]] of Object.entries(writeStates(server))) await everyTab(page, server, name, id, editable);
});

test("every tab opens while the session is recorded, and while it is processed", async (page, server) => {
  await server.tell("ollama", { mode: "hang" });
  await record(page, server);
  const { session_id: id } = await server.api("/api/recordings/current");
  await everyTab(page, server, "recording, no text yet", id, []);
  await server.say("Hello there.");
  await page.goto(`${server.url}/#spela-in`);
  await page.fill("#note", "Ask Erik");
  await page.keyboard.press("Enter");
  await see(page, "#notes", "Ask Erik");
  await everyTab(page, server, "recording", id, []);
  await page.goto(`${server.url}/#spela-in`);
  await page.click("#stop");
  await see(page, "#view h1", "Testing");
  await see(page, "#view", "Processing");
  await everyTab(page, server, "processed", id, []);
});

test("the notes of a session that nobody has processed: on its page and from a search", async (page, server) => {
  const [id] = writeStates(server).unpolished;
  await page.goto(`${server.url}/#mote-${id}`);
  await page.click("#tab-anteckningar");
  await see(page, "#panel", "Ask Erik");
  await page.reload();
  await see(page, "#panel", "Ask Erik");
  await page.goto(`${server.url}/#sok`);
  await page.fill("#q", "ask erik");
  await page.locator(`.hits a[href*="${id}"]`).first().click();
  await see(page, "#panel .on", "Ask Erik");
});

// ---------------------------------------------------------------- runner

async function main() {
  const browser = await chromium.launch();
  let failed = 0;
  for (const { name, fn, options } of tests) {
    if (process.argv[2] && !name.includes(process.argv[2])) continue;
    const { noise = [], locale = "en-US" } = options;
    const problems = [];
    const began = Date.now();
    let server;
    let context;
    try {
      server = await startServer();
      context = await browser.newContext({ locale });
      context.setDefaultTimeout(8000);
      context.on("page", (page) => {
        page.on("pageerror", (error) => problems.push(`page error: ${error.stack}`));
        page.on("console", (message) => {
          if (message.type() === "error" && !noise.some((n) => message.text().includes(n))) problems.push(message.text());
        });
      });
      const page = await context.newPage();
      await page.goto(server.login);
      await page.waitForSelector("h1");
      await fn(page, server);
      assert.deepEqual(problems, []);
      console.log(`ok    ${name} (${Date.now() - began} ms)`);
    } catch (error) {
      failed++;
      console.log(`FAIL  ${name}\n${error.stack}\n${problems.join("\n")}\n${server?.stderr ?? ""}`);
    }
    await context?.close();
    server?.child.kill("SIGINT");
    const timer = setTimeout(() => server?.child.kill("SIGKILL"), 10000);
    await server?.ended;
    clearTimeout(timer);
    if (server) fs.rmSync(path.dirname(server.output_dir), { recursive: true, force: true });
  }
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exitCode = failed ? 1 : 0;
}

main();
