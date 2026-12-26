// What is typed in an editor and not saved yet. It is kept here, not in the page, so that it
// survives that the page is drawn anew, e.g. when a restarted server has signed the browser out.
import { ask } from "./dialog.js";
import { t } from "./i18n.js";

// key -> an object with dirty(): whether there is something to lose, and `text` or words(): what it is.
const drafts = new Map();

export const getDraft = (key) => drafts.get(key);
export const keepDraft = (key, draft) => drafts.set(key, draft);
export const dropDraft = (key) => drafts.delete(key);
/** Those whose key begins with `start`: [key, draft]. Keys are kind:session or kind:session:number. */
export const draftsOf = (start) => [...drafts].filter(([key]) => key.startsWith(start));

/** A session has a new id: what is typed for it goes along. */
addEventListener("mic2md:moved", ({ detail: { from, to } }) => {
  for (const [key, draft] of [...drafts]) {
    const [kind, id, ...rest] = key.split(":");
    if (id !== from) continue;
    drafts.delete(key);
    drafts.set([kind, to, ...rest].join(":"), draft);
  }
});

/** What was typed for session `id` and isn't saved: [{key, text}]. */
export const unsavedOf = (id) => [...drafts].filter(([key, draft]) => key.split(":")[1] === id && draft.dirty())
  .map(([key, draft]) => ({ key, text: draft.words?.() ?? draft.text }));

/** Ask if something would be lost. The drafts stay, whatever the answer. */
export async function mayLose(keys) {
  if (!keys.some((key) => drafts.get(key)?.dirty())) return true;
  return (await ask(t("leave_title"), t("leave_text"), [["", t("leave_stay"), "pri"], ["yes", t("leave_drop")]])) === "yes";
}

/** For `ctx.mayLeave`, and before an editor is closed: ask, and drop the drafts after a yes. */
export async function mayDrop(keys) {
  if (!(await mayLose(keys))) return false;
  keys.forEach(dropDraft);
  return true;
}

addEventListener("beforeunload", (e) => {
  if ([...drafts.values()].some((draft) => draft.dirty())) e.preventDefault();
});
