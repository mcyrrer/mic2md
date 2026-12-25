// Menu, the local/cloud sign, messages at the bottom, and whether a recording is in progress.
import { get } from "./api.js";
import { fill, h, icon, keepFocus } from "./dom.js";
import { backendName } from "./format.js";
import { lang, setLanguage, t } from "./i18n.js";
import { sessionHash } from "./router.js";

export const ACTIVE = ["loading", "recording", "finishing", "processing"];
const POLL_MS = 5000;

// Menu entries. Add one here when its view works.
const MENU = [{ hash: "#oversikt", name: "overview", icon: "home" }];

let status = null;
let recording = "idle"; // state of the current recording, as last heard
let route = null;
let timer = 0;
let onLanguage = () => {};

export const currentStatus = () => status;

export function draw() {
  const active = ACTIVE.includes(recording);
  const busy = recording === "processing" || recording === "finishing";
  const nav = route?.nav ?? route?.name;
  const cloud = status?.cloud;
  keepFocus(() => fill(document.getElementById("side"),
    h("a", { class: "logo", href: "#oversikt" }, "mic2md"),
    h("a", { class: "btn rec", id: "recbtn", href: "#spela-in", "aria-current": nav === "record" && "page" },
      t(!active ? "record" : busy ? "processing_now" : "recording_now")),
    h("nav", { "aria-label": t("main_menu") }, MENU.map((item) =>
      h("a", { id: `menu-${item.name}`, href: item.hash, "aria-current": nav === item.name && "page" }, icon(item.icon), t(item.name)))),
    status && h("div", { id: "mode", class: cloud && "cloud" },
      h("b", null, t(cloud ? "mode_cloud" : "mode_local")),
      h("small", null, backendName(status), status.model && `, ${status.model}`),
      !status.llm_ok && status.llm_message && h("span", { class: "warn" }, status.llm_message)),
    h("button", { id: "lang", class: "txt", type: "button", lang: lang === "sv" ? "en" : "sv", onclick: () => {
      setLanguage(lang === "sv" ? "en" : "sv");
      onLanguage();
    } }, t("switch_language"))));
}

let latest = 0;

/** Ask the server for its status and the current recording. */
export async function refresh() {
  const mine = ++latest;
  const [newStatus, current] = await Promise.all([
    get("/api/status").catch(() => null),
    get("/api/recordings/current").catch(() => null),
  ]);
  if (mine !== latest) return;
  status = newStatus ?? status;
  if (current) heard(current);
  draw();
}

/** Take in what is known about the recording, from here or from the recording view. */
export function heard({ state, session_id: id }) {
  const was = ACTIVE.includes(recording);
  const now = ACTIVE.includes(state);
  const changed = recording !== state;
  recording = state;
  clearInterval(timer);
  if (now) timer = setInterval(refresh, POLL_MS);
  if (was && !now) {
    if (route?.name !== "record") {
      if (state === "failed") toast(t("recording_failed"), { href: "#spela-in" });
      else if (id) toast(t("recording_done"), { href: sessionHash(id) });
    }
    dispatchEvent(new Event("mic2md:sessions"));
  }
  if (changed) draw();
}

let hide = 0;

/** A short message. With `keep` it stays until it is closed. */
export function toast(message, { href, keep = false } = {}) {
  const el = document.getElementById("toast");
  const close = () => fill(el);
  clearTimeout(hide);
  fill(el, h("span", null, message), href && h("a", { href, onclick: close }, t("open")),
    h("button", { type: "button", class: "txt", onclick: close }, t("close")));
  if (!keep) hide = setTimeout(close, 8000);
}

export function start({ languageChanged }) {
  onLanguage = languageChanged;
  addEventListener("focus", refresh);
}

export function navigated(newRoute) {
  route = newRoute;
  draw();
  refresh();
}

/** Stop asking, for when the browser is not signed in. */
export function pause() {
  latest++;
  clearInterval(timer);
}
