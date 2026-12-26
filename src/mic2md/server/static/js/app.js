import { get, hooks } from "./api.js";
import { fill, h } from "./dom.js";
import { lostTexts } from "./editor.js";
import { hasStoredLanguage, lang, setLanguage, t } from "./i18n.js";
import { focusHeading, Router } from "./router.js";
import * as shell from "./shell.js";
import actions, { VIEWS } from "./views/actions.js";
import glossary from "./views/glossary.js";
import importing from "./views/import.js";
import overview from "./views/overview.js";
import record from "./views/record.js";
import search from "./views/search.js";
import session from "./views/session.js";
import settings from "./views/settings.js";

const TABS = ["sammanfattning", "putsad", "original", "anteckningar"];

const TYPES = ["meeting", "thoughts"];

// Add a view: one entry here and, for the menu, one in shell.js.
const ROUTES = [
  {
    name: "overview", view: overview,
    match: (path, query) => (path === "" || path === "oversikt") && { type: TYPES.includes(query.get("type")) ? query.get("type") : "", tag: query.get("tag") ?? "" },
  },
  { name: "record", view: record, match: (path) => path === "spela-in" && {} },
  { name: "search", view: search, match: (path) => path === "sok" && {} },
  {
    name: "actions", view: actions,
    match: (path) => {
      const [, view = ""] = /^atgarder(?:\/([a-z-]+))?$/.exec(path) ?? [null, null];
      return view !== null && Object.hasOwn(VIEWS, view) && { view };
    },
  },
  { name: "import", nav: "overview", view: importing, match: (path) => path === "importera" && {} },
  { name: "glossary", view: glossary, match: (path) => path === "ordlista" && {} },
  { name: "settings", view: settings, match: (path) => path === "installningar" && {} },
  {
    name: "session", nav: "overview", view: session,
    match: (path) => {
      const m = /^mote-(\d[^/]*)(?:\/([a-z]+)(?:\/(\d+))?)?$/.exec(path);
      return m && (!m[2] || TABS.includes(m[2])) && { id: m[1], tab: m[2], at: m[3] === undefined ? null : Number(m[3]) };
    },
  },
];

const notFound = {
  name: "unknown",
  view: {
    mount(ctx) {
      shell.pageTitle("");
      fill(ctx.el, message(t("not_found_title"), h("a", { href: "#oversikt" }, t("to_overview"))));
    },
  },
};

const message = (title, ...rest) => h("div", { class: "stack" }, h("h1", null, title), rest);

const main = document.getElementById("view");
const router = new Router(main, ROUTES, {
  fallback: notFound,
  onChange: shell.navigated,
  onError(ctx, error) {
    if (error.status === 404 && router.current.name === "session") fill(ctx.el, message(t("session_not_found"), lostTexts(ctx, router.current.params.id), h("a", { href: "#oversikt" }, t("to_overview"))));
    else if (error.code === "duplicate_id") {
      fill(ctx.el, message(t("duplicate_title"), h("p", null, t("duplicate", { id: router.current.params.id })),
        h("a", { href: "#oversikt" }, t("to_overview"))));
    } else {
      fill(ctx.el, message(t("error_title"), h("p", { role: "alert" }, error.message),
        h("div", null, h("button", { type: "button", class: "pri", onclick: () => router.again() }, t("retry")))));
    }
  },
});

hooks.unauthorized = () => {
  router.leave();
  shell.pause();
  shell.pageTitle("");
  fill(main, message(t("auth_title"), h("p", null, t("auth_text")),
    h("div", null, h("button", { type: "button", class: "pri", onclick: () => router.again() }, t("retry")))));
  focusHeading(main);
};

const languageChanged = () => router.again({ focus: false });

setLanguage(lang, { remember: false });
shell.start({ languageChanged, sameRoute: () => router.again() });
router.go({ focus: false });

// Without a choice made in this browser, the settings file decides over the browser's language.
if (!hasStoredLanguage()) {
  get("/api/settings").then(({ ui_language: wanted }) => {
    if (!wanted || wanted === lang || hasStoredLanguage()) return;
    setLanguage(wanted, { remember: false });
    languageChanged();
  }).catch(() => {});
}
