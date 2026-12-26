// What is typed in an editor and not saved yet. It is kept here, not in the page, so that it
// survives that the page is drawn anew, e.g. when a restarted server has signed the browser out.
import { ask } from "./dialog.js";
import { t } from "./i18n.js";

const drafts = new Map(); // key -> an object with dirty(): whether there is something to lose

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

/** For `ctx.mayLeave`, and before an editor is closed: ask if something would be lost. */
export async function mayDrop(keys) {
  const there = keys.filter((key) => drafts.has(key));
  if (there.some((key) => drafts.get(key).dirty())) {
    const yes = await ask(t("leave_title"), t("leave_text"), [["", t("leave_stay"), "pri"], ["yes", t("leave_drop")]]);
    if (yes !== "yes") return false;
  }
  there.forEach(dropDraft);
  return true;
}

addEventListener("beforeunload", (e) => {
  if ([...drafts.values()].some((draft) => draft.dirty())) e.preventDefault();
});
