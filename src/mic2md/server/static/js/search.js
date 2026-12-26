// What is searched for, the field in the menu and its shortcut. The question is only kept in
// memory: in the address it would end up in the browser's history, which may be synced.
import { h } from "./dom.js";
import { t } from "./i18n.js";

/** The question and filters of now, also when the user has left the search page. */
export const question = { q: "", type: "", tag: "", person: "", from: "", to: "" };

const KEY = "mic2md.slash";
let input = null;
let form = null;

/** Whether "/" goes to the field. A shortcut of one key must be possible to turn off. */
export function shortcut() {
  try {
    return localStorage.getItem(KEY) !== "off";
  } catch {
    return true;
  }
}

export function setShortcut(is) {
  try {
    if (is) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, "off");
  } catch {
    // storage can be blocked
  }
}

/** The menu's field, made once. The search page has its own in its place. */
export function field() {
  input = h("input", { id: "find", type: "search", maxlength: 200, autocomplete: "off", spellcheck: "false", enterkeyhint: "search" });
  form = h("form", { id: "findbox", role: "search", onsubmit: (e) => {
    e.preventDefault();
    question.q = input.value;
    input.value = "";
    location.hash = "#sok";
  } }, input);
  addEventListener("keydown", (e) => {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || e.isComposing || !shortcut()) return;
    if (e.target.closest?.("input:not([type=checkbox], [type=radio]), textarea, select, [contenteditable], dialog") || document.querySelector("dialog[open]")) return;
    const target = form.hidden ? document.getElementById("q") : input;
    if (!target) return;
    e.preventDefault();
    target.focus();
    target.select();
  });
  return form;
}

export function draw(page) {
  form.hidden = page === "search";
  input.setAttribute("aria-label", t("search_key"));
  input.placeholder = t("search_all");
}
