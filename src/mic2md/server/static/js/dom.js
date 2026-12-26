// Building DOM without HTML strings: text can only become text nodes.

/** Create an element. `on*` functions become listeners; null and false attributes are left out. */
export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) el.addEventListener(name.slice(2), value);
    else if (["value", "checked", "hidden"].includes(name)) el[name] = value;
    else el.setAttribute(name, value === true ? "" : value);
  }
  el.append(...nodes(children));
  return el;
}

const nodes = (children) => children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false);

/** Replace everything in `el`. */
export function fill(el, ...children) {
  el.replaceChildren(...nodes(children));
  return el;
}

/** Run `redraw` and put focus back on the element with the same id, if it still exists. */
export function keepFocus(redraw) {
  const id = document.activeElement?.id;
  redraw();
  if (id && document.activeElement?.id !== id) document.getElementById(id)?.focus({ preventScroll: true });
}

/** Copy what is in a text field, or select it if that isn't allowed. Resolves to what to say (a key). */
export async function copyFrom(field) {
  try {
    await navigator.clipboard.writeText(field.value);
    return "kept_copied";
  } catch {
    field.focus();
    field.select();
    return "kept_select";
  }
}

const ICONS = {
  home: ["M4 11l8-7 8 7v9H4z"],
  book: ["M5 4h14v16H5z", "M9 4v16"],
  gear: ["M4 7h2.5", "M11.5 7H20", "M4 17h8.5", "M17.5 17H20", "M6.5 7a2.5 2.5 0 105 0a2.5 2.5 0 10-5 0", "M12.5 17a2.5 2.5 0 105 0a2.5 2.5 0 10-5 0"],
  check: ["M5 12l5 5L20 7"],
  lock: ["M6 11h12v9H6z", "M9 11V7a3 3 0 016 0v4"],
};
const SVG = "http://www.w3.org/2000/svg";

export function icon(name) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("class", "i");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  for (const d of ICONS[name]) {
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

const UNWANTED = "script, style, iframe, object, embed, form, meta, base, link, img, svg";
/** The content of a page that the server made for printing. */
export function printable(page) {
  page.querySelectorAll(UNWANTED).forEach((el) => el.remove());
  for (const el of page.querySelectorAll("*")) {
    for (const { name } of [...el.attributes]) if (/^(on|style$)/i.test(name)) el.removeAttribute(name);
  }
  return document.importNode(page.querySelector("main"), true);
}

const LEVEL_DOWN = { H1: "h2", H2: "h3", H3: "h4", H4: "h5", H5: "h6", H6: "h6" };

/**
 * HTML the server rendered from Markdown (`*_html` fields only; the server has already made it
 * harmless). Headings go down one level if the text has its own h1, since the page has one.
 * `timeLink(seconds, text)` may return an element to put in place of a "(00:12:31)" time.
 */
export function serverHtml(html, { lang, timeLink } = {}) {
  const template = document.createElement("template");
  template.innerHTML = html ?? "";
  // The server lets none of these through. Should one slip past it, it stops here.
  template.content.querySelectorAll(UNWANTED).forEach((el) => el.remove());
  const root = h("div", { class: "prose", lang });
  root.append(template.content);

  if (root.querySelector("h1")) {
    for (const old of root.querySelectorAll("h1, h2, h3, h4, h5, h6")) {
      const heading = h(LEVEL_DOWN[old.tagName]);
      heading.append(...old.childNodes);
      old.replaceWith(heading);
    }
  }
  for (const a of root.querySelectorAll("a")) {
    // Only links out: a relative one would point into this app, not at a file.
    if (/^(https?|mailto):/i.test(a.getAttribute("href") ?? "")) {
      a.target = "_blank";
      a.rel = "noopener noreferrer";
    } else a.removeAttribute("href");
  }
  for (const table of root.querySelectorAll("table")) {
    const box = h("div", { class: "scroll-x", tabindex: "0" });
    table.replaceWith(box);
    box.append(table);
  }
  if (timeLink) linkTimes(root, timeLink);
  return root;
}

function linkTimes(root, timeLink) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const texts = [];
  while (walker.nextNode()) if (!walker.currentNode.parentElement.closest("a, code")) texts.push(walker.currentNode);
  for (const node of texts) {
    const parts = node.data.split(/(?<=\()(\d{1,2}:[0-5]\d:[0-5]\d)(?=\))/);
    if (parts.length === 1) continue;
    node.replaceWith(
      ...parts.map((part, i) => {
        if (i % 2 === 0) return part;
        const [hours, minutes, seconds] = part.split(":").map(Number);
        return timeLink(hours * 3600 + minutes * 60 + seconds, part) ?? part;
      }),
    );
  }
}
