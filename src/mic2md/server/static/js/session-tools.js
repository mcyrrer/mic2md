// What you can do with a session on its page: change it, export it, run the steps again and delete
// it. The page itself (views/session.js) only shows it.
import { get, patch, sessionPath } from "./api.js";
import { deleteSession } from "./deleted.js";
import { fill, h } from "./dom.js";
import { draftsOf, dropDraft, getDraft, keepDraft, mayDrop, mayLose } from "./drafts.js";
import { problemText, saveOver, textEditor } from "./editor.js";
import { exportMenu } from "./export.js";
import { t } from "./i18n.js";
import { menu } from "./menu.js";
import { chooseSteps, isBusy } from "./process.js";
import { overviewHash, sessionHash } from "./router.js";
import { toast } from "./shell.js";
import { tagPicker } from "./tags.js";

// Sessions whose id has lost its title, as the browser's history still has the old one.
const moved = new Map();
/** The id that a session has now. */
export const newId = (id) => moved.get(id) ?? id;

const splitNames = (text) => text.split(",").map((name) => name.trim()).filter(Boolean);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const FIELDS = ["title", "participants", "tags", "sensitive"];

/** Which text a tab shows and lets you change, if `fits(session)`. The notes can't be changed. */
const TEXTS = {
  sammanfattning: { fits: () => true, field: "summary", textOf: (s) => s.summary ?? "", label: "edit_summary", help: "edit_summary_help" },
  putsad: { fits: (s) => s.polished, field: "body", textOf: (s) => s.body_markdown, label: "edit_body", help: "edit_body_help" },
  original: { fits: (s) => !s.polished && s.original?.length > 0, field: "body", textOf: (s) => s.body_markdown, label: "edit_original", help: "edit_original_help" },
};

/**
 * `page`: {session(), live(), changed(session), redraw(), process(choice)}. Returns
 * {bar, form, note, draw(), panel(tab, el), editButton(tab)}.
 */
export function sessionTools(ctx, page) {
  const { id } = page.session();
  const path = sessionPath(id);
  const read = () => get(path);
  const keys = { details: `details:${id}`, sammanfattning: `summary:${id}`, putsad: `body:${id}`, original: `raw:${id}` };
  let editing = Object.keys(keys).find((name) => getDraft(keys[name])) ?? null; // one at a time
  let editor = null; // of a text
  const mine = () => [...Object.values(keys), ...draftsOf(`action:${id}:`).map(([key]) => key)];
  ctx.mayLeave = () => mayDrop(mine());
  /** Change the session. If the page has been made anew meanwhile, the new one shows it. */
  const change = async (changes) => {
    const answer = await patch(path, changes);
    if (ctx.left && answer.id === id) dispatchEvent(new CustomEvent("mic2md:session", { detail: id }));
    return answer;
  };

  const form = h("div");
  const note = h("div");
  const details = h("button", { type: "button", id: "edit-details", onclick: () => begin("details") }, t("edit"), h("span", { class: "sr" }, ` ${t("edit_what")}`));
  const item = (name, onclick, look) => h("button", { type: "button", id: `do-${name}`, class: look, onclick: () => {
    more.close();
    onclick();
  } }, t(`do_${name}`));
  const process = item("process", async () => {
    const choice = await chooseSteps(page.session());
    if (choice && !ctx.left) page.process(choice);
  });
  const hide = item("hide", markSensitive);
  const drop = item("delete", erase, "danger");
  const exports = exportMenu(ctx, page.session);
  const more = menu("more", t("more"), [process, hide, drop]);
  const bar = h("div", { class: "row tools" }, details, exports.el, more.el);

  /** Show the tools that fit how the session is now. */
  function draw() {
    const s = page.session();
    const live = page.live();
    bar.hidden = editing !== null;
    details.hidden = drop.hidden = live;
    process.hidden = live || isBusy(s.job);
    hide.hidden = s.sensitive && !s.name_shows_title;
    exports.draw();
    more.el.hidden = [process, hide, drop].every((button) => button.hidden);
    fill(note, s.name_shows_title && h("div", { class: "note split", id: "name-note" }, h("p", null, t("name_shows_title")),
      h("button", { type: "button", id: "hide-name", onclick: markSensitive }, t("retry"))));
  }

  function begin(name) {
    editing = name;
    if (name === "details") drawForm().focus();
    page.redraw();
    editor?.focus();
  }

  /** An editor has closed. `answer` is the session, if it was changed or read again. */
  function end(answer) {
    const was = editing;
    editing = editor = null;
    fill(form);
    if (ctx.left) return;
    if (answer) take(answer);
    else page.redraw();
    if (!ctx.left) document.getElementById(was === "details" ? "edit-details" : `edit-${was}`)?.focus({ preventScroll: true });
  }

  /** Show the session as it is now. It gets a new address if its title was taken out of the id. */
  function take(answer) {
    dispatchEvent(new Event("mic2md:sessions"));
    if (answer.id === id) return page.changed(answer);
    moved.set(id, answer.id);
    ctx.mayLeave = null; // what is typed goes along
    dispatchEvent(new CustomEvent("mic2md:moved", { detail: { from: id, to: answer.id } }));
    ctx.go(sessionHash(answer.id));
  }

  // ---------------------------------------------------------------- title, people, tags, sensitive

  const valuesOf = (s) => ({ title: s.title, participants: s.participants, tags: s.tags, sensitive: s.sensitive });

  function drawForm() {
    const key = keys.details;
    let draft = getDraft(key);
    if (!draft) {
      const s = page.session();
      draft = { base: s, title: s.title, people: s.participants.join(", "), tags: [...s.tags], tagText: "", sensitive: s.sensitive };
      keepDraft(key, draft);
    }
    const mine = () => ({ title: draft.title.trim(), participants: splitNames(draft.people), tags: draft.tags, sensitive: draft.sensitive });
    const changes = () => {
      const [now, old] = [mine(), valuesOf(draft.base)];
      return Object.fromEntries(FIELDS.filter((name) => !same(now[name], old[name])).map((name) => [name, now[name]]));
    };
    draft.dirty = () => !!draft.tagText.trim() || Object.keys(changes()).length > 0;
    draft.words = () => [["title", draft.title], ["participants", draft.people], ["tags", [...draft.tags, draft.tagText.trim()].filter(Boolean).join(", ")]]
      .filter(([, text]) => text.trim()).map(([name, text]) => `${t(name)}: ${text}`).join("\n");

    const title = h("input", { id: "e-title", maxlength: 200, autocomplete: "off", value: draft.title, oninput: () => { draft.title = title.value; } });
    const people = h("input", { id: "e-people", autocomplete: "off", "aria-describedby": "e-people-help", value: draft.people, oninput: () => { draft.people = people.value; } });
    const picker = tagPicker({ tags: draft.tags, text: draft.tagText, onText: (text) => { draft.tagText = text; }, signal: ctx.signal,
      search: async (q, limit, signal) => (await get(`/api/tags?${new URLSearchParams({ q, limit })}`, { signal })).items });
    picker.el.classList.add("w");
    const sensitive = h("input", { type: "checkbox", id: "e-sensitive", checked: draft.sensitive, "aria-describedby": "e-sensitive-help", onchange: () => { draft.sensitive = sensitive.checked; } });
    const problem = h("p", { class: "warn", role: "alert" });
    const clash = h("div", { class: "w" });
    const save = h("button", { id: "e-save", class: "pri" }, t("save"));
    fill(form, h("form", { class: "form details", id: "details", novalidate: true, "aria-label": t("edit_details"), onsubmit: send },
      h("div", { class: "field w" }, h("label", { for: "e-title" }, t("title")), title),
      h("div", { class: "field w" }, h("label", { for: "e-people" }, t("participants")), people, h("small", { id: "e-people-help" }, t("participants_help"))),
      picker.el,
      h("div", { class: "w" }, h("label", { class: "ck" }, sensitive, t("sensitive")), h("small", { id: "e-sensitive-help" }, t("sensitive_help"))),
      clash, h("div", { class: "w stack" }, problem, h("div", { class: "row" }, save,
        h("button", { type: "button", id: "e-cancel", onclick: async () => {
          if (!saving && await mayDrop([key])) end(null);
        } }, t("cancel"))))));
    let saving = false;

    async function send(e) {
      e?.preventDefault();
      if (saving) return;
      problem.textContent = "";
      if (!picker.commit()) {
        problem.textContent = t("tags_full");
        return picker.focus();
      }
      const wanted = changes();
      if (!Object.keys(wanted).length) {
        dropDraft(key);
        return end(null);
      }
      const sent = JSON.stringify([mine(), draft.tagText]);
      saving = true;
      form.inert = true; // what is typed now would be lost
      save.textContent = t("saving");
      let result;
      try {
        const old = valuesOf(draft.base);
        result = await saveOver(draft.base, {
          read, write: (from) => change({ revision: from.revision, ...wanted }),
          clashes: (s) => Object.keys(wanted).some((name) => !same(valuesOf(s)[name], old[name]) && !same(valuesOf(s)[name], wanted[name])),
        });
      } catch (error) {
        problem.textContent = `${t("text_kept")} ${problemText(error)}`;
      }
      saving = form.inert = false;
      save.textContent = t("save");
      if (result?.saved && JSON.stringify([mine(), draft.tagText]) !== sent) draft.base = result.saved; // typed on in a new form
      else if (result?.saved) {
        dropDraft(key);
        end(result.saved);
        if (!ctx.left) toast(t("saved"));
      } else if (result?.clash) showClash(result.clash, wanted);
      else save.focus();
    }

    /** The same field was changed somewhere else. What it says there is shown; the user chooses. */
    function showClash(now, wanted) {
      const [theirs, old] = [valuesOf(now), valuesOf(draft.base)];
      const both = Object.keys(wanted).filter((name) => !same(theirs[name], old[name]) && !same(theirs[name], wanted[name]));
      const shown = (name) => (name === "sensitive" ? t(theirs.sensitive ? "yes" : "no") : [theirs[name]].flat().join(", ") || t("empty"));
      Object.assign(draft, { base: now });
      const use = (names) => {
        const next = Object.fromEntries(names.map((name) => [name, theirs[name]]));
        if ("title" in next) draft.title = next.title;
        if ("participants" in next) draft.people = next.participants.join(", ");
        if ("tags" in next) draft.tags = [...next.tags];
        if ("sensitive" in next) draft.sensitive = next.sensitive;
      };
      use(FIELDS.filter((name) => !(name in wanted))); // changed there only
      const redraw = () => drawForm();
      const box = () => h("div", { class: "note stack", id: "e-clash" }, h("p", { class: "warn", role: "alert" }, t("clash_fields")),
        h("dl", null, both.map((name) => h("div", null, h("dt", null, t(name === "sensitive" ? "sensitive_short" : name)), h("dd", null, shown(name))))),
        h("div", { class: "row" }, h("button", { type: "submit", id: "e-mine", class: "pri" }, t("clash_mine")),
          h("button", { type: "button", id: "e-use", onclick: () => {
            use(both);
            redraw().focus();
          } }, t("clash_use"))));
      redraw().showBox(box());
    }
    return {
      focus: () => title.focus(),
      showBox(el) {
        fill(clash, el);
        save.hidden = true;
        el.querySelector("button").focus({ preventScroll: true });
        el.scrollIntoView({ block: "nearest" });
      },
    };
  }

  /** Hide the title in lists, also while the session is recorded: the file then changes all the
   * time, but not the mark. */
  async function markSensitive() {
    try {
      const { saved } = await saveOver(page.session(), {
        read, clashes: () => false, write: (from) => change({ revision: from.revision, sensitive: true }),
      });
      if (ctx.left) return;
      take(saved);
      toast(t(saved.name_shows_title ? "marked_name_left" : "marked"));
    } catch (error) {
      if (!ctx.left) toast(problemText(error));
    }
  }

  async function erase() {
    if (!(await mayLose(mine()))) return;
    try {
      await deleteSession(page.session());
      mine().forEach(dropDraft); // not before: a deletion can fail
      ctx.go(overviewHash({}));
    } catch (error) {
      if (!ctx.left) toast(problemText(error));
    }
  }

  // ---------------------------------------------------------------- summary and text

  /** Show the editor in the tab's panel, if its text is being edited. */
  function panel(tab, el) {
    if (editing !== tab || !TEXTS[tab]) return false;
    const { field, textOf, label, help } = TEXTS[tab];
    editor ??= textEditor({
      key: keys[tab], id: `edit-${field}`, label: t(label), help: t(help), lang: page.session().language, base: page.session(), textOf, read,
      write: (text, from) => change({ revision: from.revision, [field]: text }),
      done: end, errors: { invalid: "edit_no_text" },
    });
    if (el.firstChild !== editor.el) fill(el, editor.el);
    return true;
  }

  function editButton(tab) {
    const s = page.session();
    if (editing || !TEXTS[tab]?.fits(s) || page.live() || isBusy(s.job)) return null;
    return h("p", { class: "edit-text" }, h("button", { type: "button", id: `edit-${tab}`, onclick: () => begin(tab) }, t(TEXTS[tab].label)));
  }

  if (editing === "details") drawForm();
  return { bar, form, note, draw, panel, editButton };
}
