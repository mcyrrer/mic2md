import { actionGroups } from "../actions.js";
import { get, sessionPath } from "../api.js";
import { deletedBox } from "../deleted.js";
import { fill, h, keepFocus } from "../dom.js";
import { day, duration, failedText, listTitle, openActions, time } from "../format.js";
import { t } from "../i18n.js";
import { retrySession } from "../process.js";
import { overviewHash, sessionHash } from "../router.js";
import { currentStatus, jobOf, pageTitle, toast } from "../shell.js";

const PAGE = 50;

export default {
  key: () => "",

  async mount(ctx, params) {
    pageTitle(t("overview"));
    let filter = params;
    let items = [];
    let total = 0;
    let question = 0;
    const retries = new Map(); // session id -> {busy, message}

    const list = h("div");
    const choose = h("select", { id: "filter-type", "aria-label": t("filter_type"), onchange: () => {
      location.hash = overviewHash({ ...filter, type: choose.value });
    } }, [["", "all_types"], ["meeting", "type_meetings"], ["thoughts", "type_thoughts"]].map(([value, name]) => h("option", { value }, t(name))));
    const tagFilter = h("div", { class: "row" });
    const filters = h("div", { class: "row filters", hidden: true }, choose, tagFilter);
    const aside = h("div", { class: "stack big" });
    const unsaved = h("div");
    const cols = h("div", { class: "cols" }, h("section", { class: "stack" }, h("h2", null, t("recent")), h("div", null, filters, list)), aside);
    fill(ctx.el, h("div", { class: "head" }, h("h1", null, t("overview")), h("a", { class: "btn", id: "import", href: "#importera" }, t("import"))), unsaved, cols);
    ctx.listen(window, "mic2md:status", drawUnsaved);
    drawUnsaved();
    const calendar = h("div");
    const actions = h("div");
    const heading = h("h2", { id: "open-actions" });
    fill(aside, calendar, actions, deletedBox(ctx));
    loadCalendar();
    const openOnes = actionGroups(ctx, { heading: "h3", compact: true, wanted: () => false, changed: () => loadActions({ counts: true }) });
    loadActions();

    /** Text that is only in the server's memory. Without titles, as one may be sensitive. */
    function drawUnsaved() {
      const ids = currentStatus()?.unsaved ?? [];
      if (unsaved.dataset.ids === ids.join()) return; // or a link would lose the focus
      unsaved.dataset.ids = ids.join();
      fill(unsaved, ids.length > 0 && h("div", { class: "note split", role: "alert" }, h("p", { class: "warn" }, t("unsaved_warning")),
        h("div", { class: "row" }, ids.map((id) => h("a", { class: "btn", href: sessionHash(id) }, t("open_saved"))))));
    }

    async function load({ more = false } = {}) {
      const mine = ++question;
      const query = new URLSearchParams({ limit: PAGE, offset: more ? items.length : 0 });
      for (const [name, value] of Object.entries(filter)) if (value) query.set(name, value);
      drawFilters();
      if (!items.length) fill(list, h("p", { class: "dim", role: "status" }, t("loading")));
      try {
        const answer = await get(`/api/sessions?${query}`, { signal: ctx.signal });
        if (mine !== question) return;
        const seen = new Set(more ? items.map((item) => item.id) : []);
        items = [...(more ? items : []), ...answer.items.filter((item) => item.duplicate || !seen.has(item.id))];
        total = answer.total;
        keepFocus(draw);
      } catch (error) {
        if (ctx.left || mine !== question) return;
        const box = h("div", { class: "stack", role: "alert" }, h("p", { class: "warn" }, error.message),
          h("div", null, h("button", { type: "button", id: "reload", onclick: () => load({ more }) }, t("retry"))));
        if (items.length) toast(error.message);
        else {
          filters.hidden = false; // also a way out of the error
          fill(list, box);
        }
      }
    }

    function draw() {
      const filtered = filter.type || filter.tag;
      const empty = !items.length && !filtered;
      filters.hidden = empty;
      fill(list,
        items.length ? h("ul", { class: "line" }, items.map(row)) : filtered ? h("p", null, t("no_match"))
          : h("div", { class: "note stack tight" }, h("h3", null, t("empty_title")), h("p", null, t("empty_text")),
            h("div", null, h("a", { class: "btn", href: "#spela-in" }, t("record")))),
        items.length < total && h("p", null, h("button", { type: "button", id: "more", onclick: () => load({ more: true }) }, t("show_more"))));
    }

    /** The first open actions of all sessions. One that is ticked stays until the list is read again. */
    async function loadActions({ counts = false } = {}) {
      const answer = await get("/api/actions?status=open", { signal: ctx.signal }).catch(() => null);
      if (!answer) return;
      if (counts) {
        if (heading.isConnected) heading.textContent = openActions(answer.counts.open);
        return;
      }
      openOnes.show(answer.items.slice(0, 5));
      heading.textContent = openActions(answer.counts.open);
      keepFocus(() => fill(actions, answer.items.length > 0 && h("section", { class: "stack" }, heading, openOnes.el, h("p", null, h("a", { href: "#atgarder", id: "all-actions" }, t("all_actions"))))));
    }

    function drawFilters() {
      choose.value = filter.type;
      fill(tagFilter, filter.tag && [h("span", { class: "tag" }, t("filter_tag", { tag: filter.tag })),
        h("a", { href: overviewHash({ type: filter.type }) }, t("clear_filter"))]);
    }

    function row(item) {
      const about = [day(item.started), item.duration !== null && duration(item.duration),
        item.type === "thoughts" && t("type_thoughts").toLowerCase(), item.participants.join(", ")].filter(Boolean).join(", ");
      const retry = jobOf(item.id) ? { busy: true, message: t(jobOf(item.id).status === "waiting" ? "process_queued" : "process_running") } : retries.get(item.id);
      return h("li", { class: `t-${item.type}`, "data-id": item.id }, item.duplicate ? duplicate(item, about) : [h("a", { href: sessionHash(item.id), id: `s-${item.id}` },
          h("b", null, listTitle(item)), h("time", { datetime: item.started }, time(item.started)),
          h("p", null, about), item.tags.length > 0 && h("p", null, item.tags.join(", "))),
        (item.failed_steps.length > 0 || retry?.busy) && h("div", { class: "retry" },
          !retry?.busy && h("p", null, failedText(item.failed_steps)),
          h("p", { class: "dim", role: "status" }, retry?.message),
          !retry?.busy && h("button", { type: "button", id: `retry-${item.id}`, "aria-describedby": `s-${item.id}`, onclick: () => again(item) }, t("retry")))]);
    }

    /** Two files with one id: the server can't tell which one is meant, so there is no link. */
    const duplicate = (item, about) => h("div", { class: "station" }, h("b", null, listTitle(item)), h("time", { datetime: item.started }, time(item.started)),
      h("p", null, about), h("p", { class: "warn" }, t("duplicate", { id: item.id })));

    async function again(item) {
      retries.set(item.id, { busy: true, message: t("process_running") });
      keepFocus(draw);
      const result = await retrySession(ctx, item);
      if (ctx.left) return;
      if (result?.status === "done") {
        retries.delete(item.id);
        toast(result.message, { href: sessionHash(item.id) });
        try {
          const session = await get(sessionPath(item.id), { signal: ctx.signal });
          // Lists never show a sensitive title, its people or its tags.
          const fresh = session.sensitive ? { ...session, title: "", tags: [], participants: [] } : session;
          items = items.map((old) => (old.id === item.id ? fresh : old));
        } catch {
          return load();
        }
      } else retries.set(item.id, { busy: false, message: result?.message ?? "" });
      const lost = !document.activeElement || document.activeElement === document.body;
      draw();
      if (lost) document.getElementById(result?.status === "done" ? `s-${item.id}` : `retry-${item.id}`)?.focus({ preventScroll: true });
    }

    async function loadCalendar() {
      const answer = await get("/api/calendar/current", { signal: ctx.signal }).catch(() => null);
      if (!answer?.items.length) return;
      fill(calendar, h("div", { class: "note stack" }, h("h2", null, t("calendar_now")),
        answer.items.map((event) => h("div", null, h("p", null, event.title || t("untitled")), h("small", null, event.participants.join(", ")))),
        h("div", null, h("a", { class: "btn", href: "#spela-in" }, t("prepare")))));
    }

    ctx.listen(window, "mic2md:jobs", () => keepFocus(draw));
    ctx.listen(window, "mic2md:sessions", () => {
      load();
      loadActions();
    });
    await load();
    return {
      update(next) {
        filter = next;
        items = []; // they belong to the old filter
        load();
      },
    };
  },
};
