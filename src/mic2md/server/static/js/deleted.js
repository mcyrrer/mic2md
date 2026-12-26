// Sessions deleted since the page was opened. The server doesn't list its trash, so the way back is
// kept here: in a message at once, and on the overview for as long as the page is open.
import { ApiError, post, remove, sessionPath } from "./api.js";
import { fill, h } from "./dom.js";
import { problemText } from "./editor.js";
import { listTitle } from "./format.js";
import { t } from "./i18n.js";
import { sessionHash } from "./router.js";
import { toast } from "./shell.js";

let deleted = []; // {trash_id, id, title}, the latest first; never a sensitive title

export async function deleteSession(session) {
  let saved;
  try {
    saved = await remove(`${sessionPath(session.id)}?${new URLSearchParams({ revision: session.revision })}`);
  } catch (error) {
    if (error.code !== "conflict") throw error;
    // It has something in it that the user has not seen: show that first.
    dispatchEvent(new CustomEvent("mic2md:session", { detail: session.id }));
    throw new ApiError(409, "changed", t("delete_changed"));
  }
  const item = { trash_id: saved.trash_id, id: session.id, title: listTitle(session) };
  deleted.unshift(item);
  changed();
  toast(t("deleted", { title: item.title }), { action: { text: t("undo"), run: () => restore(item, { show: true }) } });
}

async function restore(item, { show = false } = {}) {
  try {
    await post(`/api/trash/${encodeURIComponent(item.trash_id)}/restore`);
  } catch (error) {
    if (error.status === 404) forget(item);
    toast(problemText(error, { conflict: "restore_taken", not_found: "restore_gone" }));
    return;
  }
  forget(item);
  if (show) location.hash = sessionHash(item.id);
  toast(t("restored", { title: item.title }), show ? {} : { href: sessionHash(item.id) });
}

function forget(item) {
  deleted = deleted.filter((other) => other !== item);
  changed();
}

function changed() {
  dispatchEvent(new Event("mic2md:sessions"));
  dispatchEvent(new Event("mic2md:deleted"));
}

/** The box on the overview. */
export function deletedBox(ctx) {
  const el = h("div", { id: "deleted" });
  function draw() {
    const had = el.contains(document.activeElement);
    fill(el, deleted.length > 0 && h("section", { class: "stack" }, h("h2", { tabindex: "-1" }, t("deleted_title")), h("p", { class: "dim" }, t("deleted_help")),
      h("ul", { class: "plain" }, deleted.map((item) => h("li", { class: "split" }, h("span", { id: `gone-${item.trash_id}` }, item.title),
        h("button", { type: "button", id: `undo-${item.trash_id}`, "aria-describedby": `gone-${item.trash_id}`, onclick: () => restore(item) }, t("undo_delete")))))));
    if (had) (el.querySelector("button") ?? document.querySelector("#view h1"))?.focus({ preventScroll: true });
  }
  ctx.listen(window, "mic2md:deleted", draw);
  draw();
  return el;
}
