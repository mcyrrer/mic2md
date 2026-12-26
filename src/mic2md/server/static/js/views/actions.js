// The actions page: open ones, owners to confirm, done ones and decisions of every session.
import { actionGroups, bySession, groupHead } from "../actions.js";
import { get } from "../api.js";
import { draftsOf, mayDrop } from "../drafts.js";
import { fill, h, keepFocus } from "../dom.js";
import { clock } from "../format.js";
import { plural, t } from "../i18n.js";
import { sessionHash } from "../router.js";
import { pageTitle, toast } from "../shell.js";

/** The end of the address -> what is shown, its text and the name of its count. */
export const VIEWS = {
  "": ["open", "actions_open"], "att-bekrafta": ["unconfirmed", "actions_unconfirmed"], klara: ["done", "actions_done"], beslut: ["decisions", "decisions"],
};
const PAGE = 40; // sessions
const WANTED = { open: (a) => !a.done, done: (a) => a.done, unconfirmed: (a) => !a.done && a.owner && !a.owner_confirmed };

export default {
  key: () => "",

  async mount(ctx, params) {
    let { view } = params;
    let counts = null;
    let asked = 0;
    let groups;
    let limit = PAGE;
    pageTitle(t("actions"));
    const nav = h("nav", { class: "tabs", "aria-label": t("actions_views") });
    const body = h("div", { class: "narrow" });
    fill(ctx.el, h("div", { class: "head" }, h("h1", null, t("actions"))), nav, body);

    function drawNav() {
      keepFocus(() => fill(nav, Object.entries(VIEWS).map(([path, [name, label]]) =>
        h("a", { id: `show-${name}`, href: `#atgarder${path && `/${path}`}`, "aria-current": path === view && "page" }, t(label), counts && h("span", { class: "count" }, ` ${counts[name]}`)))));
      // On a narrow screen the row scrolls: keep the chosen one in view.
      const chosen = nav.querySelector("[aria-current]");
      nav.scrollLeft = Math.max(0, chosen.offsetLeft + chosen.offsetWidth - nav.offsetLeft - nav.clientWidth);
    }

    async function load({ quiet = false } = {}) {
      const mine = ++asked;
      const name = VIEWS[view][0];
      if (!quiet) fill(body, h("p", { class: "dim", role: "status" }, t("loading")));
      try {
        const [list, decisions] = await Promise.all([
          get(`/api/actions?status=${name === "decisions" ? "unconfirmed" : name}`, { signal: ctx.signal }),
          name === "decisions" && get("/api/decisions", { signal: ctx.signal }),
        ]);
        if (mine !== asked) return;
        counts = list.counts;
        drawNav();
        if (name === "decisions") drawDecisions(decisions.items);
        else drawActions(name, list.items);
      } catch (error) {
        if (ctx.left || mine !== asked) return;
        if (quiet) return toast(error.message);
        fill(body, h("div", { class: "stack", role: "alert" }, h("p", { class: "warn" }, error.message),
          h("div", null, h("button", { type: "button", id: "reload", onclick: () => load() }, t("retry")))));
      }
    }

    /** At most `limit` sessions, and a button for more. */
    function page(items, draw) {
      const ids = [...new Set(items.map((item) => item.session.id))];
      const some = new Set(ids.slice(0, limit));
      return [items.filter((item) => some.has(item.session.id)), ids.length > limit && h("p", null, h("button", { type: "button", id: "more", onclick: () => {
        limit += PAGE;
        keepFocus(draw);
      } }, t("show_more")))];
    }

    function drawActions(name, items) {
      groups ??= actionGroups(ctx, { wanted: WANTED[name], changed: count });
      if (!items.length && !groups.editing()) return fill(body, h("p", null, t(`none_${name}`)));
      const [some, more] = page(items, () => drawActions(name, items));
      groups.show(some);
      keepFocus(() => fill(body, name === "unconfirmed" && h("p", { class: "dim help" }, t("unconfirmed_help")), groups.el, more));
    }

    function drawDecisions(items) {
      if (!items.length) return fill(body, h("p", null, t("none_decisions")));
      const [some, more] = page(items, () => drawDecisions(items));
      keepFocus(() => fill(body, h("div", { class: "stack big" }, bySession(some, "decision").map((group) => {
        const { session, entries } = group;
        return h("section", null, groupHead(group), session.sensitive ? h("p", { class: "hidden-text" }, plural("hidden_decisions", entries.length))
          : h("ul", { class: "plain" }, entries.map((d) => h("li", { lang: session.language }, d.text, " ", d.at !== null && h("small", null, session.duplicate ? clock(d.at)
            : h("a", { href: sessionHash(session.id, "original", d.at), lang: document.documentElement.lang, "aria-label": t("time_link", { time: clock(d.at) }) }, clock(d.at)))))));
      })), more));
    }

    /** What was changed here stays in view until the list is read again; only the counts follow. */
    async function count() {
      const mine = asked;
      const answer = await get("/api/actions?status=unconfirmed", { signal: ctx.signal }).catch(() => null);
      if (!answer || mine !== asked) return;
      counts = answer.counts;
      drawNav();
    }

    drawNav();
    ctx.mayLeave = () => mayDrop(draftsOf("action:").map(([key]) => key));
    ctx.listen(window, "mic2md:sessions", () => load({ quiet: true }));
    ctx.listen(window, "mic2md:actions", (e) => ctx.el.contains(e.detail.from) || load({ quiet: true }));
    ctx.listen(document, "visibilitychange", () => document.hidden || load({ quiet: true })); // changed in Obsidian, maybe
    await load();
    return {
      redraws: (next) => next.view !== view,
      update(next) {
        view = next.view;
        groups = null;
        limit = PAGE;
        drawNav();
        load();
      },
    };
  },
};
