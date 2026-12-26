// A button that shows a box of choices under it.
import { h } from "./dom.js";

/** {el, close()}. `content` stays in the page, so what is chosen in it is kept. */
export function menu(id, text, content) {
  const box = h("div", { id: `${id}-box`, class: "popover stack tight", hidden: true }, content);
  const button = h("button", { type: "button", id, "aria-expanded": "false", "aria-controls": box.id, onclick: () => show(box.hidden) }, text,
    h("span", { "aria-hidden": "true" }, " ▾"));
  const el = h("div", { class: "menu" }, button, box);

  function show(open) {
    box.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    const change = open ? "addEventListener" : "removeEventListener";
    document[change]("pointerdown", outside);
    document[change]("focusin", outside);
  }
  function outside(e) {
    if (!el.contains(e.target)) show(false);
  }
  el.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || box.hidden) return;
    e.preventDefault();
    close();
  });
  /** Close it, with the focus on its button so that it isn't lost. */
  function close() {
    show(false);
    button.focus({ preventScroll: true });
  }
  return { el, close };
}
