// The web UI in Chromium against the real server, engine and pipeline, with a fake microphone,
// Whisper and Ollama (real_server.py):  node tests/ui/real.test.js [name filter]
// Needs Playwright with Chromium. PYTHON=<path> picks the Python; default: the one in .venv, else uv's.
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

// ---------------------------------------------------------------- runner

async function main() {
  const browser = await chromium.launch();
  let failed = 0;
  for (const { name, fn, options } of tests) {
    if (process.argv[2] && !name.includes(process.argv[2])) continue;
    const { noise = [] } = options;
    const problems = [];
    const began = Date.now();
    let server;
    let context;
    try {
      server = await startServer();
      context = await browser.newContext({ locale: "en-US" });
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
