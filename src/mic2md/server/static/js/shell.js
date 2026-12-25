// Menu, the local/cloud sign, messages at the bottom, and what is known about the server's state:
// its status and the current recording. Views hear about changes through events on window:
// "mic2md:status", "mic2md:recording" (one has started; detail is the Recording) and
// "mic2md:sessions" (the list may have changed).
import { get } from "./api.js";
import { fill, h, icon } from "./dom.js";
import { destination } from "./format.js";
import { lang, setLanguage, t } from "./i18n.js";
import * as notes from "./notes.js";
import { sessionHash } from "./router.js";

export const ACTIVE = ["loading", "recording", "finishing", "processing"];
export const LIVE = ["loading", "recording"];
const RECORDING = "/api/recordings/current";
const POLL_MS = 5000;

// Menu entries. Add one here when its view works.
const MENU = [{ hash: "#oversikt", name: "overview", icon: "home" }];

let status = null; // null: not known (yet)
let statusFailed = false;
let recording = null; // the last Recording heard of
let route = null;
let on = null; // {languageChanged(), sameRoute()}
let parts = null; // the menu's elements
let paused = false;

/** The latest status, or null if it can't be read. */
export const currentStatus = () => status;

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
    nav: h("nav"),
    items: MENU.map((item) => {
      const label = h("span");
      return { ...item, label, el: h("a", { id: `menu-${item.name}`, href: item.hash, onclick: again }, icon(item.icon), label) };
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
    parts.record, parts.nav, parts.box, parts.language);
}

export function draw() {
  const state = recording?.state;
  const nav = route?.nav ?? route?.name;
  setText(parts.record, t(LIVE.includes(state) ? "recording_now" : ACTIVE.includes(state) ? "processing_now" : "record"));
  setCurrent(parts.record, nav === "record");
  parts.nav.setAttribute("aria-label", t("main_menu"));
  for (const item of parts.items) {
    setText(item.label, t(item.name));
    setCurrent(item.el, nav === item.name);
  }
  parts.box.hidden = !status && !statusFailed;
  parts.box.classList.toggle("cloud", !!status?.cloud);
  setText(parts.mode, t(!status ? "mode_unknown" : status.cloud ? "mode_cloud" : "mode_local"));
  setText(parts.where, status ? destination(status) : "");
  setText(parts.warning, status && !status.llm_ok ? status.llm_message : "");
  setText(parts.language, t("switch_language"));
  parts.language.lang = lang === "sv" ? "en" : "sv";
}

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

export function refresh() {
  if (document.hidden || paused) return;
  refreshStatus();
  fetchRecording().catch(() => {});
}

/** Take in a Recording, from here or from the recording view. */
export function heard(next) {
  version++;
  const was = ACTIVE.includes(recording?.state);
  const now = ACTIVE.includes(next.state);
  const another = recording?.session_id !== next.session_id;
  notes.follow(next, LIVE.includes(next.state));
  recording = { ...next };
  clearInterval(pollTimer);
  if (now) pollTimer = setInterval(() => document.hidden || fetchRecording().catch(() => {}), POLL_MS);
  draw();
  if (now && (!was || another)) dispatchEvent(new CustomEvent("mic2md:recording", { detail: next }));
  if (was && !now) {
    if (route?.name !== "record") {
      if (next.state === "failed") toast(t("recording_failed"), { href: "#spela-in" });
      else if (next.session_id) toast(t("recording_done"), { href: sessionHash(next.session_id) });
    }
    dispatchEvent(new Event("mic2md:sessions"));
  }
}

// ---------------------------------------------------------------- messages

let hide = 0;

/** A short message at the bottom. Text the user wrote belongs in notes.js, not here. */
export function toast(message, { href } = {}) {
  const el = document.getElementById("toast");
  const close = () => fill(el);
  clearTimeout(hide);
  fill(el, h("span", null, message), href && h("a", { href, onclick: close }, t("open")),
    h("button", { type: "button", class: "txt", onclick: close }, t("close")));
  hide = setTimeout(close, 8000);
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

/** Stop asking, and hide private text, for when the browser is not signed in. */
export function pause() {
  paused = true;
  clearInterval(pollTimer);
  clearTimeout(statusTimer);
  document.getElementById("kept").hidden = true;
}
