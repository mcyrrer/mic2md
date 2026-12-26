// Import a text from elsewhere: pasted, or read from a file here in the browser.
import { get, post } from "../api.js";
import { fill, h } from "../dom.js";
import { dropDraft, keepDraft, mayDrop } from "../drafts.js";
import { problemText } from "../editor.js";
import { number } from "../format.js";
import { lang, t } from "../i18n.js";
import { isBusy, startSteps, whereText } from "../process.js";
import { sessionHash } from "../router.js";
import { currentStatus, pageTitle, refreshJobs, toast } from "../shell.js";
import { tagPicker } from "../tags.js";

const MAX_BYTES = 2 * 1024 * 1024; // of the whole request, see server/limits.py
const megabytes = (n) => number(Math.ceil((n / 1024 / 1024) * 10) / 10);

// Kept while the user looks at other pages.
function emptyForm() {
  const made = { text: "", source: "", title: "", people: "", tags: [], tagText: "", started: "", type: "", language: "", sensitive: false, process: true };
  made.dirty = () => [made.text, made.title, made.people, made.tagText].some((text) => text.trim()) || made.tags.length > 0;
  return made;
}
let form = null;
let sending = null; // {form, outcome}: a form on its way to the server, also when the user has left

/** Send a form. `outcome` resolves to {session, message} or {error}. The page that shows the form
 * then, if there is one, says how it went (`watched`); else a message does. */
function deliver(sent, body, wanted) {
  const now = { form: sent, watched: () => false };
  now.outcome = (async () => {
    let session;
    try {
      session = await post("/api/import", body);
    } catch (error) {
      sending = null;
      if (!now.watched()) toast(problemText(error, REASONS), { href: "#importera" });
      return { error };
    }
    sending = null;
    if (form === sent) {
      form = null;
      dropDraft("import");
    }
    dispatchEvent(new Event("mic2md:sessions"));
    const job = wanted ? await startSteps(session, wanted) : null;
    if (isBusy(job)) refreshJobs();
    toast([t("imported"), typeof job === "string" && job].filter(Boolean).join(" "), now.watched() ? {} : { href: sessionHash(session.id) });
    return { session };
  })();
  sending = now;
}
const REASONS = { invalid_date: "import_date", invalid: "import_invalid" };

/** The names in front matter at the top of the text that have a value. */
function given(text) {
  const [, head = ""] = /^\uFEFF?---[ \t]*\r?\n([^]*?)\r?\n---/.exec(text) ?? [];
  return new Set([...head.matchAll(/^(\w+):[ \t]*\S/gm)].map((m) => m[1].toLowerCase()));
}

/** The text of a file, or throws a string for the user. */
async function readFile(file) {
  if (!/\.(md|markdown|txt)$/i.test(file.name)) throw t("import_kind");
  if (file.size > MAX_BYTES) throw t("import_large", { size: megabytes(file.size), max: megabytes(MAX_BYTES) });
  const bytes = new Uint8Array(await file.arrayBuffer().catch(() => { throw t("import_unreadable"); }));
  const encoding = bytes[0] === 0xff && bytes[1] === 0xfe ? "utf-16le" : bytes[0] === 0xfe && bytes[1] === 0xff ? "utf-16be" : "utf-8";
  try {
    const text = new TextDecoder(encoding, { fatal: true }).decode(bytes);
    if (text.includes("\0")) throw new TypeError();
    return text;
  } catch {
    throw t("import_encoding");
  }
}

export default {
  key: () => "",

  async mount(ctx) {
    pageTitle(t("import"));
    form ??= emptyForm();
    keepDraft("import", form); // for the warning when the browser's tab is closed
    const defaults = await get("/api/settings", { signal: ctx.signal }).catch(() => ({}));
    if (ctx.left) return;
    let known = new Set();

    const said = h("small", { id: "file-help", role: "status" }, t("import_file_help"));
    const file = h("input", { type: "file", id: "i-file", accept: ".md,.markdown,.txt,text/plain,text/markdown", "aria-describedby": "file-help", onchange: choose });
    const text = h("textarea", { id: "i-text", rows: 12, "aria-describedby": "text-help", value: form.text, oninput: () => {
      form.text = text.value;
      if (!form.text.trim()) form.source = "";
      drawKnown();
    } });
    const textHelp = h("small", { id: "text-help" });
    const field = (name, attrs = {}) => {
      const el = h("input", { id: `i-${name}`, autocomplete: "off", value: form[name], ...attrs, oninput: () => { form[name] = el.value; } });
      return el;
    };
    const title = field("title", { maxlength: 200 });
    const people = field("people", { "aria-describedby": "i-people-help" });
    const peopleField = h("div", { class: "field w" }, h("label", { for: "i-people" }, t("participants")), people, h("small", { id: "i-people-help" }, t("participants_help")));
    const started = field("started", { type: "datetime-local", "aria-describedby": "i-started-help" });
    const picker = tagPicker({ tags: form.tags, text: form.tagText, onText: (typed) => { form.tagText = typed; }, signal: ctx.signal,
      search: async (q, limit, signal) => (await get(`/api/tags?${new URLSearchParams({ q, limit })}`, { signal })).items });
    picker.el.classList.add("w");
    const type = h("select", { id: "i-type", onchange: () => { form.type = type.value; drawKnown(); } });
    const language = h("select", { id: "i-lang", onchange: () => { form.language = language.value; } });
    const sensitive = h("input", { type: "checkbox", id: "i-sensitive", checked: form.sensitive, onchange: () => { form.sensitive = sensitive.checked; } });
    const process = h("input", { type: "checkbox", id: "i-process", checked: form.process, "aria-describedby": "i-where", onchange: () => {
      form.process = process.checked;
      showWhere();
    } });
    const where = h("p", { id: "i-where" });
    const problem = h("p", { class: "warn", role: "alert" });
    const submit = h("button", { id: "i-send", class: "pri big-btn" }, t("import_do"));
    let shown = null; // the status that `where` tells about
    function showWhere() {
      shown = currentStatus();
      where.textContent = process.checked ? whereText(shown) : t("import_plain");
      where.className = process.checked && (!shown || shown.cloud) ? "warn" : "dim";
    }

    /** What front matter in the text says is used unless something else is chosen here. */
    function drawKnown() {
      const now = given(form.text);
      if ([...now].join() === [...known].join() && type.options.length) return showPeople();
      known = now;
      const list = (el, name, items, otherwise) => {
        const fromText = known.has(name);
        fill(el, fromText && h("option", { value: "" }, t("import_from_text")), items.map(([value, label]) => h("option", { value }, label)));
        el.value = form[name] || (fromText ? "" : otherwise);
      };
      list(type, "type", [["meeting", t("type_meeting")], ["thoughts", t("type_thoughts")]], defaults.type ?? "meeting");
      list(language, "language", [["sv", t("lang_sv")], ["en", t("lang_en")]], defaults.sources?.language === "default" ? lang : defaults.language ?? lang);
      textHelp.textContent = known.size ? t("import_front") : "";
      showPeople();
    }
    const showPeople = () => { peopleField.hidden = type.value === "thoughts"; };

    async function choose() {
      const [chosen] = file.files;
      if (!chosen) return;
      problem.textContent = "";
      try {
        const read = await readFile(chosen);
        if (ctx.left) return;
        form.text = text.value = read;
        form.source = chosen.name;
        said.textContent = t("import_read", { name: chosen.name });
        drawKnown();
        if (!form.title && !known.has("meeting")) form.title = title.value = chosen.name.replace(/\.\w+$/, "").slice(0, 200);
      } catch (error) {
        said.textContent = "";
        problem.textContent = typeof error === "string" ? error : t("import_unreadable");
      }
      file.value = ""; // the same file can be chosen again
    }

    function refuse(message, el) {
      problem.textContent = message;
      el.focus();
    }

    async function send(e) {
      e.preventDefault();
      if (sending) return;
      problem.textContent = "";
      if (!form.text.trim()) return refuse(t("import_empty"), text);
      if (!picker.commit()) return refuse(t("tags_full"), picker);
      const body = { text: form.text, title: form.title.trim(), started: form.started, language: language.value, type: type.value,
        participants: type.value === "thoughts" ? [] : form.people.split(",").map((name) => name.trim()).filter(Boolean),
        tags: [...form.tags], sensitive: form.sensitive, source_name: form.source };
      const size = new Blob([JSON.stringify(body)]).size;
      if (size > MAX_BYTES) return refuse(t("import_large", { size: megabytes(size), max: megabytes(MAX_BYTES) }), text);
      deliver(form, body, form.process && { steps: ["polish", "tags", "actions", "summary"], status: shown });
      await follow();
    }

    /** The form can't be changed or sent again until its answer has come. */
    async function follow() {
      const { outcome } = sending;
      sending.watched = () => !ctx.left;
      // `inert` also takes the focus: it comes back with the page of the import, or below.
      formEl.inert = true;
      submit.textContent = t("importing");
      const { session, error } = await outcome;
      if (ctx.left) return;
      if (session) return ctx.go(sessionHash(session.id));
      formEl.inert = false;
      submit.textContent = t("import_do");
      refuse(problemText(error, REASONS), error.code === "invalid_date" ? started : submit);
    }

    const formEl = h("form", { class: "form", id: "importform", novalidate: true, onsubmit: send },
      h("div", { class: "field w" }, h("label", { for: "i-file" }, t("import_file")), file, said),
      h("div", { class: "field w" }, h("label", { for: "i-text" }, t("import_text")), textHelp, text),
      h("div", { class: "field w" }, h("label", { for: "i-title" }, t("title")), title),
      peopleField, picker.el,
      h("label", null, t("filter_type"), type), h("label", null, t("language"), language),
      h("div", { class: "field w" }, h("label", { for: "i-started" }, t("import_started")), started, h("small", { id: "i-started-help" }, t("import_started_help"))),
      h("label", { class: "ck w" }, sensitive, t("sensitive")),
      h("div", { class: "w" }, h("label", { class: "ck" }, process, t("import_process")), where),
      h("div", { class: "w stack" }, problem, h("div", { class: "row" }, submit, h("button", { type: "button", id: "i-clear", onclick: async () => {
        if (!(await mayDrop(["import"])) || ctx.left) return;
        form = null;
        location.hash = "#oversikt";
      } }, t("cancel")))));
    ctx.listen(window, "mic2md:status", showWhere);
    showWhere();
    drawKnown();
    if (sending?.form === form) follow();
    fill(ctx.el, h("div", { class: "head" }, h("div", { class: "stack tight" }, h("h1", null, t("import")), h("p", { class: "dim" }, t("import_help")))), formEl);
  },
};
