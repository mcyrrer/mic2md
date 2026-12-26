// Tag field with autocomplete (ARIA combobox with a listbox popup).
import { fill, h } from "./dom.js";
import { plural, t } from "./i18n.js";

export const MAX_TAGS = 8;
const DEBOUNCE_MS = 120;
const SHOWN = 6;

// Python's idea of whitespace, which differs from JavaScript's \s in a few characters.
const SPACE = "\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const TRIM = new RegExp(`^[${SPACE}]+|[${SPACE}]+$`, "g");
const SEPARATORS = new RegExp(`[${SPACE}_/]+`, "g");

/** Same result as `llm.normalize_tag`; tests/ui/normalize_cases.json is checked against both. */
export function normalizeTag(tag) {
  return tag
    .normalize("NFC")
    .replace(TRIM, "")
    .replace(/^#+/, "")
    .toLowerCase()
    .replace(SEPARATORS, "-")
    .replace(/[^\p{L}\p{N}-]/gu, "")
    .replace(/-{2,}/g, "-")
    .replace(/^-+|-+$/g, "");
}

let count = 0;

/**
 * @param {object} o
 * @param {string[]} o.tags the chosen tags; changed in place
 * @param {(q: string, limit: number, signal: AbortSignal) => Promise<{tag, count}[]>} o.search
 * @param {string} [o.text] what is already typed in the field
 * @param {(text: string) => void} [o.onText] called with what is typed
 * @param {AbortSignal} o.signal aborted when the view goes away
 * @returns {{el: HTMLElement, commit: () => boolean, focus: () => void}} `commit` adds text still in the field, and
 *   returns false if there was no room for it.
 */
export function tagPicker({ tags, search, signal, text = "", onText = () => {} }) {
  const id = `tags${++count}`;
  let found = []; // the latest answer from the server
  let answered = null; // the text it was for
  let options = []; // what the list shows: {tag, count?}
  let active = -1;
  let open = false;
  let timer = 0;
  let pending = null; // AbortController of the search in progress

  // The roles are explicit because display:contents removes them in some browsers.
  const chips = h("ul", { class: "chips", role: "list", "aria-label": t("tags") });
  const list = h("ul", { class: "opts", id: `${id}-list`, role: "listbox", "aria-label": t("tags_suggestions"), hidden: true });
  const help = h("small", { id: `${id}-help` });
  const said = h("span", { class: "sr", role: "status" });
  const input = h("input", {
    id: `${id}-input`, role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false",
    "aria-controls": list.id, "aria-describedby": help.id, autocomplete: "off", autocapitalize: "off",
    spellcheck: "false", maxlength: 200, value: text,
  });
  const box = h("div", { class: "box", onclick: (e) => e.target === box && input.focus() }, chips, input);
  const el = h("div", { class: "field pick" }, h("label", { for: input.id }, t("tags")),
    h("div", { class: "pick" }, box, list), help, said);

  const full = () => tags.length >= MAX_TAGS;

  function drawChips() {
    fill(chips, tags.map((tag) => h("li", { role: "listitem" }, tag, h("button", {
      type: "button", "aria-label": t("tag_remove", { tag }), onclick: () => { remove(tag); input.focus(); },
    }, "×"))));
    help.textContent = t(full() ? "tags_full" : "tags_help");
  }

  function setText(value) {
    input.value = value;
    onText(value);
  }

  /** Options from the latest answer that still fit what is typed, plus "create". */
  function drawList() {
    const q = normalizeTag(input.value);
    options = [];
    if (open && !full()) {
      options = found.filter(({ tag }) => !tags.includes(tag) && tag.includes(q)).slice(0, SHOWN);
      // Not before the server has said whether the tag exists.
      if (q && answered === q && !tags.includes(q) && !found.some(({ tag }) => tag === q)) options.push({ tag: q });
    }
    active = Math.min(active, options.length - 1);
    fill(list, options.map((option, i) => h("li", {
      id: `${id}-${i}`, role: "option", "aria-selected": String(i === active),
      // Keep focus in the field, so the list stays open until the click.
      onmousedown: (e) => e.preventDefault(), onclick: () => add(option.tag),
    },
    h("span", null, option.count === undefined ? t("tag_create", { tag: option.tag }) : emphasis(option.tag, q)),
    h("small", null, option.count === undefined ? t("tag_new") : plural("tag_count", option.count)))));
    list.hidden = !options.length;
    input.setAttribute("aria-expanded", String(!!options.length));
    if (active >= 0) {
      input.setAttribute("aria-activedescendant", `${id}-${active}`);
      list.children[active].scrollIntoView({ block: "nearest" });
    } else input.removeAttribute("aria-activedescendant");
  }

  function stop() {
    clearTimeout(timer);
    pending?.abort();
    pending = null;
  }

  /** Ask the server, after a pause in the typing. Only the newest question's answer is used. */
  function lookUp(delay) {
    stop();
    if (full()) return;
    timer = setTimeout(async () => {
      const mine = (pending = new AbortController());
      const q = normalizeTag(input.value);
      // Without an answer there are no suggestions, but a new tag can still be made.
      const items = await search(q, SHOWN + tags.length, mine.signal).catch(() => []);
      if (pending !== mine) return;
      found = items;
      answered = q;
      drawList();
    }, delay);
  }

  function show() {
    open = true;
    active = -1;
    drawList();
  }

  function hide() {
    open = false;
    active = -1;
    stop();
    drawList();
  }

  function add(text) {
    const tag = normalizeTag(text);
    if (tag && !tags.includes(tag)) {
      if (full()) return false;
      tags.push(tag);
      said.textContent = t("tag_added", { tag });
    }
    setText("");
    active = -1;
    drawChips();
    drawList();
    if (open) lookUp(0);
    return true;
  }

  function remove(tag) {
    tags.splice(tags.indexOf(tag), 1);
    said.textContent = t("tag_removed", { tag });
    drawChips();
    drawList();
    if (open) lookUp(0);
  }

  function typed() {
    const parts = input.value.split(",");
    const rest = parts.pop();
    // What there was no room for stays in the field.
    const left = parts.filter((part) => normalizeTag(part) && !add(part));
    setText(parts.length ? [...left, rest.trimStart()].join(",") : input.value);
    show();
    lookUp(DEBOUNCE_MS);
  }

  input.addEventListener("input", (e) => e.isComposing || typed());
  input.addEventListener("compositionend", typed);
  input.addEventListener("focus", () => { show(); lookUp(0); });
  input.addEventListener("blur", hide);
  // A pasted list has a tag on each line, but the field would join the lines.
  input.addEventListener("paste", (e) => {
    const pasted = e.clipboardData.getData("text");
    if (!/[\r\n]/.test(pasted.trim())) return;
    e.preventDefault();
    input.setRangeText(pasted.trim().replace(/\s*[\r\n]+\s*/g, ","), input.selectionStart, input.selectionEnd, "end");
    typed();
  });
  input.addEventListener("keydown", (e) => {
    // Safari ends the composition before the Enter that ended it; that one has code 229.
    if (e.isComposing || e.keyCode === 229) return;
    const n = options.length;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) { show(); lookUp(0); return; }
      if (!n) return;
      if (e.key === "ArrowDown") active = (active + 1) % n;
      else active = active <= 0 ? n - 1 : active - 1;
      drawList();
    } else if (e.key === "Enter") {
      e.preventDefault(); // never submits the form
      add(active >= 0 ? options[active].tag : input.value);
    } else if (e.key === "Tab" && active >= 0) {
      e.preventDefault();
      add(options[active].tag);
    } else if (e.key === "Escape" && open) {
      e.preventDefault();
      hide();
    } else if (e.key === "Backspace" && !e.repeat && !input.value && tags.length) {
      remove(tags.at(-1));
    }
  });
  signal.addEventListener("abort", stop);

  drawChips();
  return { el, focus: () => input.focus(), commit: () => !normalizeTag(input.value) || add(input.value) };
}

function emphasis(tag, q) {
  const at = q ? tag.indexOf(q) : -1;
  return at < 0 ? tag : [tag.slice(0, at), h("b", null, q), tag.slice(at + q.length)];
}
