import { get } from "../api.js";
import { fill, h, icon, keepFocus } from "../dom.js";
import { clock, day, listTitle, time } from "../format.js";
import { plural, t } from "../i18n.js";
import { remember } from "../place.js";
import { sessionHash } from "../router.js";
import { question, setShortcut, shortcut } from "../search.js";
import { pageTitle } from "../shell.js";

const PAGE = 20;
const MOST = 100; // that the server gives at once
const PAUSE = 250; // ms without typing before a question is sent
const TABS = { summary: "sammanfattning", actions: "sammanfattning", notes: "anteckningar", body: "putsad", original: "original" };
const FILTERS = ["type", "tag", "person", "from", "to"];

let last = null; // {key, items, total}: shown at once when the user comes back
// Not when a session was changed, hidden or deleted: its title must not come back, even for a moment.
for (const name of ["mic2md:sessions", "mic2md:moved"]) addEventListener(name, () => { last = null; });
let followed = null; // id of the link that was followed

export default {
  key: () => "",

  async mount(ctx) {
    pageTitle(t("search")); // never what is searched for
    let running = false;
    let again = false;
    let limit = PAGE;
    let tries = 0;
    let stop = () => {}; // the timer of the next question

    const input = (name, attrs) => h("input", { id: `q-${name}`, value: question[name], autocomplete: "off", oninput: (e) => {
      question[name] = e.target.value;
      later();
    }, ...attrs });
    const q = input("q", { id: "q", type: "search", maxlength: 200, spellcheck: "false", enterkeyhint: "search", "aria-describedby": "q-help" });
    const type = h("select", { id: "q-type", onchange: () => {
      question.type = type.value;
      later(0);
    } }, [["", "all_types"], ["meeting", "type_meetings"], ["thoughts", "type_thoughts"]].map(([value, name]) => h("option", { value }, t(name))));
    type.value = question.type;
    const tags = h("datalist", { id: "q-tags" });
    const fields = { tag: input("tag", { list: "q-tags", maxlength: 200 }), person: input("person", { maxlength: 200 }), from: input("from", { type: "date" }), to: input("to", { type: "date" }) };
    const summary = h("summary");
    const clear = h("button", { type: "button", id: "q-clear", onclick: () => {
      for (const name of FILTERS) question[name] = "";
      type.value = "";
      for (const field of Object.values(fields)) field.value = "";
      type.focus();
      later(0);
    } }, t("filters_clear"));
    const wrong = h("p", { class: "warn", role: "alert" });
    const filters = h("details", { id: "filters", open: FILTERS.some((name) => question[name]) || innerWidth > 760 }, summary,
      h("div", { class: "form filter-form" }, h("label", null, t("filter_type"), type), h("label", null, t("filter_tag_name"), fields.tag, tags),
        h("label", null, t("filter_person"), fields.person), h("label", null, t("filter_from"), fields.from), h("label", null, t("filter_to"), fields.to),
        h("div", { class: "field" }, clear)), wrong);
    const slash = h("input", { type: "checkbox", id: "q-slash", checked: shortcut(), onchange: () => setShortcut(slash.checked) });
    const status = h("p", { role: "status", id: "q-status" });
    const progress = h("div", { id: "q-progress" });
    const list = h("ol", { class: "plain found" });
    const more = h("p");
    fill(ctx.el, h("div", { class: "head" }, h("h1", null, t("search"))),
      h("form", { class: "stack", role: "search", onsubmit: (e) => {
        e.preventDefault();
        later(0);
      } }, h("label", { for: "q" }, t("search_text")), q, h("p", { class: "dim", id: "q-help" }, t("search_help"), " ", t("search_private")), filters),
      h("div", { class: "narrow results" }, status, progress, list, more),
      h("label", { class: "ck slash" }, slash, t("search_shortcut")));

    get("/api/tags?limit=100", { signal: ctx.signal }).then(({ items }) => fill(tags, items.map(({ tag }) => h("option", { value: tag }))), () => {});

    const filled = () => FILTERS.filter((name) => question[name].trim()).length;
    function drawFilters() {
      summary.textContent = filled() ? t("filters_on", { n: filled() }) : t("filters");
      clear.disabled = !filled();
      wrong.textContent = question.from && question.to && question.from > question.to ? t("filter_dates") : "";
    }

    /** Ask when there has been no typing for a moment. */
    function later(ms = PAUSE) {
      drawFilters();
      limit = PAGE;
      tries = 0;
      stop();
      stop = ctx.timeout(ask, ms);
    }

    function current() {
      if (!/[\p{L}\p{N}]/u.test(question.q)) return null;
      const query = new URLSearchParams({ q: question.q.trim(), limit });
      for (const name of FILTERS) if (question[name].trim()) query.set(name, question[name].trim());
      return query.toString();
    }

    /** One question at a time. An answer to something that is no longer asked is not shown. */
    async function ask() {
      stop();
      if (running) {
        again = true;
        return;
      }
      running = true;
      again = false;
      const key = current();
      let result = null;
      let failure = null;
      const slow = key && ctx.timeout(() => status.textContent || (status.textContent = t("searching")), 300);
      if (key) await get(`/api/search?${key}`, { signal: ctx.signal }).then((answer) => { result = answer; }, (error) => { failure = error; });
      slow?.();
      running = false;
      if (ctx.left) return;
      if (again || key !== current()) return ask();
      if (failure) return failed(failure);
      tries = 0;
      show(key, result);
      if (result?.indexing) stop = ctx.timeout(ask, 1000);
    }

    function failed(error) {
      if (error.status === 401) return;
      const busy = error.status === 503;
      if (busy && ++tries <= 8) {
        fill(progress, h("p", { class: "dim", role: "status" }, t("search_busy")));
        stop = ctx.timeout(ask, 500 * tries);
        return;
      }
      status.textContent = "";
      fill(progress, h("div", { class: "note split", role: "alert" }, h("p", { class: "warn" }, busy ? t("search_busy_still") : error.message),
        h("button", { type: "button", id: "q-retry", onclick: () => {
          tries = 0;
          q.focus();
          ask();
        } }, t("retry"))));
    }

    function show(key, answer) {
      last = answer && { key, items: answer.items, total: answer.total };
      const found = !answer ? "" : answer.total ? plural("search_found", answer.total) : answer.indexing ? "" : t("search_none");
      if (status.textContent !== found) status.textContent = found;
      const { done, total } = answer?.indexing ?? {};
      if (!answer?.indexing) fill(progress);
      else if (progress.querySelector("progress")) {
        Object.assign(progress.querySelector("progress"), { max: total, value: done });
        progress.querySelector("p").textContent = t("search_indexing", { done, total });
      } else fill(progress, h("div", { class: "note stack tight" }, h("p", { id: "q-indexing" }, t("search_indexing", { done, total })), h("progress", { max: total, value: done, "aria-labelledby": "q-indexing" })));
      keepFocus(() => {
        fill(list, answer?.items.map(row));
        fill(more, answer && answer.items.length < answer.total && answer.items.length < MOST && h("button", { type: "button", id: "more", onclick: () => {
          limit = Math.min(MOST, limit + PAGE);
          ask();
        } }, t("show_more")));
      });
    }

    function row({ session: s, hits }) {
      const title = [s.sensitive && icon("lock"), listTitle(s)];
      const id = `found-${s.id}`;
      const about = [`${day(s.started)} ${time(s.started)}`, s.type === "thoughts" && t("type_thoughts").toLowerCase(), s.participants.join(", ")].filter(Boolean).join(", ");
      return h("li", null, h("h2", null, s.duplicate ? title : h("a", { id, href: sessionHash(s.id), onclick: () => { followed = id; } }, title)),
        h("p", { class: "dim" }, about, s.tags.length > 0 && `. ${s.tags.join(", ")}`),
        s.sensitive && h("p", { class: "hidden-text" }, t("search_hidden")),
        s.duplicate && h("p", { class: "warn" }, t("duplicate", { id: s.id })),
        hits.length > 0 && h("ul", { class: "hits" }, hits.map((hit, i) => place(s, hit, i))));
    }

    function place(s, { field, at, before, match, after }, i) {
      const tab = TABS[field];
      const words = [h("small", null, t(`hit_${field}`), at !== null && [" ", h("span", { class: "ts" }, clock(at))]), " ",
        h("span", { lang: s.language, class: "snippet" }, before, h("mark", null, match), after)];
      if (s.duplicate) return h("li", null, h("div", null, words));
      const id = `found-${s.id}-${i}`;
      return h("li", null, h("a", { id, href: sessionHash(s.id, tab, at), onclick: (e) => {
        followed = id;
        // A new tab only gets the time: the words are in this page's memory.
        if (tab && !(e.metaKey || e.ctrlKey || e.shiftKey)) remember({ id: s.id, tab, before, match, after });
      } }, words));
    }

    ctx.listen(window, "mic2md:sessions", () => later());
    drawFilters();
    if (last?.key === current()) show(last.key, { ...last, indexing: null });
    ask();
    return {
      focus() {
        const active = document.activeElement; // the menu's field is hidden by now, but may still have it
        if (active.id !== "find" && document.getElementById("side").contains(active)) return true; // another language
        const link = followed && document.getElementById(followed);
        followed = null;
        if (link) {
          link.focus({ preventScroll: true });
          link.scrollIntoView({ block: "center" });
        } else q.focus();
        return true;
      },
      update() {},
    };
  },
};
