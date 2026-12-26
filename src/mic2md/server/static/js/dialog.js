// A question in a dialog.
import { h } from "./dom.js";

let count = 0;

/**
 * Resolves to the value of the chosen button, or "" if the dialog is closed in another way, such
 * as Escape or that the page changes. `buttons` are [value, text, class]; the first one gets the
 * focus unless `content` has something to fill in, so it should be harmless.
 */
export function ask(title, content, buttons) {
  return new Promise((resolve) => {
    const id = `ask${++count}`;
    const dialog = h("dialog", { "aria-labelledby": id },
      h("form", { method: "dialog", class: "stack" }, h("h2", { id }, title),
        [content].flat().map((part) => (typeof part === "string" ? h("p", null, part) : part)),
        h("div", { class: "row" }, buttons.map(([value, text, look]) => h("button", { value, class: look }, text)))));
    dialog.addEventListener("close", () => {
      dialog.remove();
      resolve(dialog.returnValue);
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}
