// Menu, the local/cloud sign, messages at the bottom, and what is known about the server's state:
// its status, the current recording and the jobs. Views hear about changes through events on window:
// "mic2md:status", "mic2md:recording" (one has started; detail is the Recording), "mic2md:state"
// (it has another state), "mic2md:jobs" (others run or wait), "mic2md:sessions" (the list may
// have changed), "mic2md:session" (one has; detail is its id) and "mic2md:moved" ({from, to}: one has
// a new id).
import { errorText, get } from "./api.js";
import { fill, h, icon } from "./dom.js";
import { destination } from "./format.js";
import { lang, setLanguage, t } from "./i18n.js";
import * as notes from "./notes.js";
import { sessionHash } from "./router.js";
import * as search from "./search.js";

export const ACTIVE = ["loading", "recording", "finishing"];
export const LIVE = ["loading", "recording"];
const RECORDING = "/api/recordings/current";
const POLL_MS = 5000; // while something goes on
const IDLE_MS = 15000; // a recording can start in another tab

// Menu entries. Add one here when its view works.
const MENU = [
  { hash: "#oversikt", name: "overview", icon: "home" },
  { hash: "#atgarder", name: "actions", icon: "check" },
  { hash: "#ordlista", name: "glossary", label: "menu_glossary", icon: "book" },
  { hash: "#installningar", name: "settings", icon: "gear" },
];

let status = null; // null: not known (yet)
let statusFailed = false;
let recording = null; // the last Recording heard of
let streaming = false; // the recording view hears about it as it happens
let jobs = []; // that run or wait
let printing = ""; // the title while a page is printed: the browser suggests it as file name
let pageName = "";
let route = null;
let on = null; // {languageChanged(), sameRoute()}
let parts = null; // the menu's elements
let paused = false;

/** The latest status, or null if it can't be read. */
export const currentStatus = () => status;
/** The recording's state and session, or null when there is none. */
export const currentRecording = () => (ACTIVE.includes(recording?.state) ? recording : null);
/** What the user should know about how a session was recorded; "" if nothing. */
export const recordingNotice = (id) =>
  recording?.session_id === id && recording.state === "done" && recording.error ? errorText(recording.error) : "";
/** The job of a session that runs or waits, if any. */
export const jobOf = (id) => jobs.find((job) => job.session_id === id);

/** What the browser's tab says. A dot in front tells that the microphone is on. */
export function pageTitle(text = pageName) {
  pageName = text;
  const title = [text, "mic2md"].filter(Boolean).join(" – ");
  document.title = printing || (recording?.state === "recording" ? `● ${title}` : title);
}

/** Give what is printed a title of its own; "" takes it away again. */
export function printTitle(text) {
  printing = text;
  pageTitle();
}

// ---------------------------------------------------------------- menu

function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

function setCurrent(el, is) {
  if (is) el.setAttribute("aria-current", "page");
  else el.removeAttribute("aria-current");
}

/** Make the menu, once: redrawing it would swallow clicks and lose the keyboard focus. */
function build() {
  const again = (e) => {
    if (e.currentTarget.getAttribute("href") !== location.hash || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    on.sameRoute();
  };
  parts = {
    record: h("a", { class: "btn rec", id: "recbtn", href: "#spela-in", onclick: again }),
    work: h("a", { id: "work", hidden: true, onclick: again }),
    nav: h("nav"),
    items: MENU.map((item) => {
      const label = h("span");
      return { name: item.name, text: item.label ?? item.name, label, el: h("a", { id: `menu-${item.name}`, href: item.hash, onclick: again }, icon(item.icon), label) };
    }),
    mode: h("b"),
    where: h("small"),
    warning: h("span", { class: "warn" }),
    language: h("button", { id: "lang", class: "txt", type: "button", onclick: () => {
      setLanguage(lang === "sv" ? "en" : "sv");
      on.languageChanged();
    } }),
  };
  parts.box = h("div", { id: "mode", hidden: true }, parts.mode, parts.where, parts.warning);
  parts.nav.append(...parts.items.map(({ el }) => el));
  fill(document.getElementById("side"), h("a", { class: "logo", href: "#oversikt", onclick: again }, "mic2md"),
    parts.record, parts.work, search.field(), parts.nav, parts.box, parts.language);
}

export function draw() {
  const state = recording?.state;
  const nav = route?.nav ?? route?.name;
  setText(parts.record, t({ loading: "starting", recording: "recording_now", finishing: "saving_now" }[state] ?? "record"));
  setCurrent(parts.record, nav === "record");
  parts.work.hidden = !jobs.length;
  if (jobs.length) {
    setText(parts.work, t(jobs[0].status === "waiting" ? "process_queued" : "process_running"));
    parts.work.setAttribute("href", sessionHash(jobs[0].session_id));
  }
  pageTitle();
  search.draw(nav);
  parts.nav.setAttribute("aria-label", t("main_menu"));
  for (const item of parts.items) {
    setText(item.label, t(item.text));
    setCurrent(item.el, nav === item.name);
  }
  parts.box.hidden = !status && !statusFailed;
  parts.box.classList.toggle("cloud", !!status?.cloud);
  setText(parts.mode, t(!status ? "mode_unknown" : status.cloud ? "mode_cloud" : "mode_local"));
  setText(parts.where, status ? destination(status) : "");
  setText(parts.warning, status && !status.llm_ok ? llmText({ code: status.llm_code, message: status.llm_message }) : "");
  setText(parts.language, t("switch_language"));
  parts.language.lang = lang === "sv" ? "en" : "sv";
}

/** What went wrong with the LLM, with the name of the model. */
export const llmText = (error) => errorText(error, { model: status?.model ?? "" });

// ---------------------------------------------------------------- server state

let statusAsked = 0;
let statusTimer = 0;

/** Read the status again. Resolves to it, or to null if it can't be read. */
export async function refreshStatus() {
  const mine = ++statusAsked;
  clearTimeout(statusTimer);
  const answer = await get("/api/status").catch(() => null);
  if (mine !== statusAsked) return status ?? answer;
  status = answer;
  statusFailed = !answer;
  if (!answer && !paused) statusTimer = setTimeout(refreshStatus, POLL_MS);
  draw();
  dispatchEvent(new Event("mic2md:status"));
  return status;
}

let version = 0; // goes up each time something is heard about the recording
let pollTimer = 0;

/** Read the current recording. An answer that something newer has overtaken is asked for again. */
export async function fetchRecording(options) {
  for (;;) {
    const mine = version;
    const answer = await get(RECORDING, options);
    if (mine !== version) continue;
    heard(answer);
    return answer;
  }
}

let jobsAsked = 0;

/** Read which jobs run or wait, and tell about those that have ended. */
export async function refreshJobs() {
  const mine = ++jobsAsked;
  const answer = await get("/api/jobs").catch(() => null);
  if (!answer || mine !== jobsAsked) return; // an old answer would bring back a job that has ended
  const old = jobs;
  jobs = answer.items;
  const key = (list) => list.map(({ id, status: how }) => `${id} ${how}`).join();
  if (key(old) === key(jobs)) return;
  draw();
  dispatchEvent(new Event("mic2md:jobs"));
  const ended = old.filter((job) => !jobs.some(({ id }) => id === job.id));
  if (!ended.length) return;
  dispatchEvent(new Event("mic2md:sessions"));
  for (const { id, session_id } of ended) {
    if (watching(session_id)) continue; // its page tells
    const { status: how } = await get(`/api/jobs/${encodeURIComponent(id)}`).catch(() => ({}));
    if (["done", "failed"].includes(how) && !watching(session_id)) toast(t(`process_${how}`), { href: sessionHash(session_id) });
  }
}

const watching = (id) => route?.name === "session" && route.params?.id === id;

/** For the recording view: whether it gets the events, so that there is no need to ask. */
export function setStreaming(is) {
  streaming = is;
}

function poll() {
  clearTimeout(pollTimer);
  if (paused) return;
  const active = !!currentRecording();
  pollTimer = setTimeout(async () => {
    // A hidden tab asks only to take away the dot in its title when the recording has ended.
    if (!document.hidden || active) {
      if (status?.unsaved?.length) refreshStatus(); // until it is in the file
      await Promise.all([streaming || fetchRecording().catch(() => {}), document.hidden || refreshJobs()]);
    }
    poll();
  }, active || jobs.length || status?.unsaved?.length ? POLL_MS : IDLE_MS);
}

export function refresh() {
  if (document.hidden || paused) return;
  refreshStatus();
  if (!streaming) fetchRecording().catch(() => {});
  refreshJobs().then(poll);
}

/** Take in a Recording, from here or from the recording view. */
export function heard(next) {
  version++;
  const was = ACTIVE.includes(recording?.state);
  const now = ACTIVE.includes(next.state);
  const another = recording?.session_id !== next.session_id;
  const changed = another || recording?.state !== next.state;
  notes.follow(next, LIVE.includes(next.state));
  recording = { ...next };
  draw();
  if (was !== now) poll();
  if (changed) dispatchEvent(new Event("mic2md:state"));
  if (now && (!was || another)) closeToast(); // about the last one, and in the way on a small screen
  if (now && (!was || another)) dispatchEvent(new CustomEvent("mic2md:recording", { detail: next }));
  if (was && !now) {
    if (route?.name !== "record") {
      if (next.state === "failed") toast(t("recording_failed"), { href: "#spela-in" });
      else if (next.session_id) toast(t("recording_saved"), watching(next.session_id) ? {} : { href: sessionHash(next.session_id) });
    }
    refreshJobs();
    refreshStatus(); // whether everything is in the file
    dispatchEvent(new Event("mic2md:sessions"));
  }
}

// ---------------------------------------------------------------- messages

let hide = 0;

function closeToast() {
  clearTimeout(hide);
  fill(document.getElementById("toast"));
}

/** A short message at the bottom, with a link or a way to undo. Text the user wrote belongs in notes.js, not here. */
export function toast(message, { href, undo } = {}) {
  const el = document.getElementById("toast");
  const close = closeToast;
  clearTimeout(hide);
  fill(el, h("span", null, message), href && h("a", { href, onclick: close }, t("open")),
    undo && h("button", { type: "button", id: "undo", onclick: () => { close(); undo(); } }, t("undo")),
    h("button", { type: "button", class: "txt", onclick: close }, t("close")));
  // Not while somebody is on their way to a button.
  const later = () => (el.matches(":hover, :focus-within") ? (hide = setTimeout(later, 2000)) : close());
  hide = setTimeout(later, undo ? 12000 : 8000);
}

// ---------------------------------------------------------------- start

export function start(callbacks) {
  on = callbacks;
  build();
  addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", refresh);
}

export function navigated(newRoute) {
  route = newRoute;
  paused = false;
  draw();
  notes.draw();
  refresh();
}

/** Stop asking, for when the browser is not signed in. */
export function pause() {
  paused = true;
  recording = null; // not known any more
  jobs = [];
  clearTimeout(pollTimer);
  clearTimeout(statusTimer);
  notes.signedOut();
}
