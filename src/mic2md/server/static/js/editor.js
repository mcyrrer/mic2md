// Saving over a file that others change, too, and a text field that does it.
import { copyFrom, fill, h } from "./dom.js";
import { dropDraft, getDraft, keepDraft, mayDrop, unsavedOf } from "./drafts.js";
import { known, t } from "./i18n.js";

/** Why a change wasn't saved. The same code can mean other things elsewhere, so these are texts of
 * their own; `own` are keys for this very call: {code: key}. */
export const problemText = (error, own = {}) => (Object.hasOwn(own, error.code) ? t(own[error.code]) : known(`edit_${error.code}`) ?? error.message);

/**
 * Save something that was read as `base`. If the file has changed since, it is read again: when the
 * change is about something else (`clashes(now)` is false), the save is made on top of it.
 * Resolves to {saved: answer} or {clash: now}.
 */
export async function saveOver(base, { write, read, clashes }) {
  let from = base;
  for (let tries = 0; ; tries++) {
    try {
      return { saved: await write(from) };
    } catch (error) {
      if (error.code !== "conflict" || tries >= 4) throw error;
    }
    const now = await read();
    if (clashes(now)) return { clash: now };
    from = now;
  }
}

/** For a session that is gone: what was typed for it, to copy. Null if there is nothing. */
export function lostTexts(ctx, id) {
  const texts = unsavedOf(id);
  if (!texts.length) return null;
  ctx.mayLeave = () => mayDrop(texts.map(({ key }) => key));
  return h("div", { class: "note stack", id: "lost" }, h("h2", { id: "lost-title" }, t("lost_title")), h("p", null, t("lost_text")), texts.map(({ text }, i) => {
    const field = h("textarea", { id: `lost-${i}`, readonly: true, rows: Math.min(12, 2 + text.split("\n").length), "aria-labelledby": "lost-title", value: text });
    const said = h("p", { role: "status" });
    return h("div", { class: "stack tight" }, field, h("div", { class: "row" },
      h("button", { type: "button", id: `lost-copy-${i}`, onclick: async () => { said.textContent = t(await copyFrom(field)); } }, t("kept_copy")), said));
  }));
}

/**
 * A text field with buttons to save and to go back.
 *
 * `key` names the draft. `base` is what was read, and `textOf(base)` the text in it.
 * `write(text, from)` saves and resolves to what `read()` would give. `done(answer)` is called
 * after a save, and with null when the user gave up. `stays`: the field is always on the page.
 */
export function textEditor({ key, id, label, help, lang, rows = 16, base, textOf, write, read, done, errors, stays = false }) {
  const draft = getDraft(key) ?? { text: textOf(base), base, clash: null };
  draft.dirty = () => draft.text !== textOf(draft.base);
  keepDraft(key, draft);
  let saving = false;

  const text = h("textarea", { id, rows, lang, "aria-describedby": `${id}-help`, spellcheck: "true", value: draft.text, oninput: () => {
    draft.text = text.value;
    said.textContent = "";
    drawButtons();
  } });
  const problem = h("p", { class: "warn", role: "alert" });
  const said = h("p", { class: "dim", role: "status" });
  const clash = h("div");
  const save = h("button", { type: "button", id: `${id}-save`, class: "pri", onclick: () => send() }, t("save"));
  const back = h("button", { type: "button", id: `${id}-back`, onclick: giveUp }, t(stays ? "undo_changes" : "cancel"));
  const buttons = h("div", { class: "row" }, save, back, said);
  const el = h("div", { class: "stack editor" }, h("div", { class: "field" }, h("label", { for: id }, label), h("small", { id: `${id}-help` }, help), text),
    problem, clash, buttons);

  function drawButtons() {
    buttons.hidden = !!draft.clash;
    if (stays) back.hidden = !draft.dirty();
  }

  /** Both texts, for the user to choose; the own one can still be changed. */
  function drawClash() {
    const now = draft.clash;
    const theirs = now && h("textarea", { id: `${id}-theirs`, readonly: true, rows: Math.min(rows, 10), lang, value: textOf(now) });
    fill(clash, now && h("div", { class: "note stack", id: `${id}-clash` }, h("p", { class: "warn", role: "alert" }, t("clash_text")),
      h("label", null, t("clash_theirs"), theirs),
      h("div", { class: "row" }, h("button", { type: "button", id: `${id}-mine`, class: "pri", onclick: () => {
        settle(now);
        send();
      } }, t("clash_mine")), h("button", { type: "button", id: `${id}-use`, onclick: () => {
        settle(now);
        finish(now);
      } }, t("clash_use")))));
    drawButtons();
  }

  function settle(now) {
    Object.assign(draft, { base: now, clash: null });
    drawClash();
  }

  function finish(answer) {
    if (!stays) {
      dropDraft(key);
      return done(answer);
    }
    draft.base = answer;
    draft.text = text.value = textOf(answer);
    drawButtons();
    done(answer);
    text.focus({ preventScroll: true });
  }

  async function send() {
    if (saving) return;
    if (!draft.dirty()) return stays ? undefined : finish(draft.base);
    saving = true;
    text.readOnly = true; // nothing can be typed that isn't in what is saved
    save.setAttribute("aria-disabled", "true");
    problem.textContent = "";
    said.textContent = t("saving");
    const mine = draft.text;
    let result;
    try {
      result = await saveOver(draft.base, { read, write: (from) => write(mine, from),
        clashes: (now) => textOf(now) !== textOf(draft.base) && textOf(now) !== mine });
    } catch (error) {
      problem.textContent = `${t("text_kept")} ${problemText(error, errors)}`;
    }
    saving = false;
    text.readOnly = false;
    save.removeAttribute("aria-disabled");
    said.textContent = "";
    if (result?.saved && draft.text !== mine) draft.base = result.saved; // typed on in a new field, after the page was made anew
    else if (result?.saved) {
      finish(result.saved);
      said.textContent = t("saved");
    } else if (result?.clash) {
      draft.clash = result.clash;
      drawClash();
      document.getElementById(`${id}-mine`)?.focus({ preventScroll: true });
      clash.scrollIntoView({ block: "nearest" });
    } else save.focus({ preventScroll: true });
  }

  async function giveUp() {
    if (saving || !(await mayDrop([key]))) return;
    if (!stays) return done(null);
    draft.text = text.value = textOf(draft.base);
    keepDraft(key, draft);
    problem.textContent = "";
    drawButtons();
    text.focus({ preventScroll: true });
  }

  drawClash();
  return { el, focus: () => text.focus({ preventScroll: true }) };
}
