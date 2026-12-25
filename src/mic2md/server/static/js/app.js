import { get, hooks } from "./api.js";
import { fill, h } from "./dom.js";
import { hasStoredLanguage, lang, setLanguage, t } from "./i18n.js";
import { focusHeading, Router } from "./router.js";
import * as shell from "./shell.js";
import overview from "./views/overview.js";
import record from "./views/record.js";
import session from "./views/session.js";

const TABS = ["sammanfattning", "putsad", "original", "anteckningar"];

// Add a view: one entry here and, for the menu, one in shell.js.
const ROUTES = [
  {
    name: "overview", view: overview,
    match: (path, query) => (path === "" || path === "oversikt") && { type: query.get("type") ?? "", tag: query.get("tag") ?? "" },
  },
  { name: "record", view: record, match: (path) => path === "spela-in" && {} },
  {
    name: "session", nav: "overview", view: session,
    match: (path) => {
      const m = /^mote-([^/]+)(?:\/([a-z]+)(?:\/(\d+))?)?$/.exec(path);
      return m && (!m[2] || TABS.includes(m[2])) && { id: m[1], tab: m[2], at: m[3] === undefined ? null : Number(m[3]) };
    },
  },
];

const notFound = {
  name: "unknown",
  view: {
    mount(ctx) {
      document.title = "mic2md";
      fill(ctx.el, message(t("not_found_title"), h("a", { href: "#oversikt" }, t("to_overview"))));
    },
  },
};

const message = (title, ...rest) => h("div", { class: "stack" }, h("h1", null, title), rest);

const main = document.getElementById("main");
const router = new Router(main, ROUTES, {
  fallback: notFound,
  onChange: shell.navigated,
  onError(ctx, error) {
    if (error.status === 404) fill(ctx.el, message(t("session_not_found"), h("a", { href: "#oversikt" }, t("to_overview"))));
    else {
      fill(ctx.el, message(t("error_title"), h("p", { role: "alert" }, error.message),
        h("div", null, h("button", { type: "button", class: "pri", onclick: () => router.go({ force: true }) }, t("retry")))));
    }
  },
});

hooks.unauthorized = () => {
  router.leave();
  shell.pause();
  document.title = "mic2md";
  fill(main, message(t("auth_title"), h("p", null, t("auth_text")),
    h("div", null, h("button", { type: "button", class: "pri", onclick: () => router.go({ force: true }) }, t("retry")))));
  focusHeading(main);
};

function languageChanged() {
  router.go({ focus: false, force: true });
}

setLanguage(lang, { remember: false });
shell.start({ languageChanged });
router.go({ focus: false });

// Without a choice made in this browser, the settings file decides over the browser's language.
if (!hasStoredLanguage()) {
  get("/api/settings").then(({ ui_language: wanted }) => {
    if (!wanted || wanted === lang || hasStoredLanguage()) return;
    setLanguage(wanted, { remember: false });
    languageChanged();
  }).catch(() => {});
}
