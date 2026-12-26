// Exporting a session: files, the clipboard and the browser's print dialog, which also makes PDFs.
import { getFile, sessionPath } from "./api.js";
import { fill, h, printable } from "./dom.js";
import { ask } from "./dialog.js";
import { problemText } from "./editor.js";
import { t } from "./i18n.js";
import { menu } from "./menu.js";
import { printTitle, toast } from "./shell.js";

export function exportMenu(ctx, session) {
  const notes = h("input", { type: "checkbox", id: "x-notes" });
  const original = h("input", { type: "checkbox", id: "x-original" });
  const notesRow = h("label", { class: "ck" }, notes, t("export_notes"));
  const originalRow = h("label", { class: "ck" }, original, t("export_original"));
  const warning = h("p", { id: "x-warning" }, t("export_sensitive"));
  let busy = false;

  const button = (name, run) => h("button", { type: "button", id: `x-${name}`, onclick: async () => {
    if (busy) return;
    busy = true;
    try {
      await run();
    } catch (error) {
      if (!ctx.left) toast(problemText(error));
    }
    busy = false;
  } }, t(`export_${name}`));
  const path = (format) => {
    const query = new URLSearchParams({ format });
    if (notes.checked && !notesRow.hidden) query.set("notes", "1");
    if (original.checked && !originalRow.hidden) query.set("original", "1");
    return sessionPath(session().id, `/export?${query}`);
  };

  async function save(format) {
    const { blob, name } = await getFile(path(format), { signal: ctx.signal });
    const link = h("a", { href: URL.createObjectURL(blob), download: name || `mic2md.${format}` });
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    box.close();
    toast(t("export_saved", { name: link.download }));
  }

  async function copy() {
    const text = getFile(path("md"), { signal: ctx.signal }).then(({ blob }) => blob.text());
    text.catch(() => {}); // told about below
    try {
      // The promise goes in at once: Safari only allows copying right after the click.
      await navigator.clipboard.write([new ClipboardItem({ "text/plain": text.then((all) => new Blob([all], { type: "text/plain" })) })]);
    } catch {
      const all = await text;
      if (ctx.left) return;
      if (!(await navigator.clipboard?.writeText(all).then(() => true, () => false))) return byHand(all);
    }
    box.close();
    toast(t("copied"));
  }

  function byHand(all) {
    const field = h("textarea", { readonly: true, rows: 10, "aria-label": t("export_copy"), value: all });
    const answer = ask(t("export_copy"), [t("kept_select"), field], [["", t("close"), "pri"]]);
    field.focus();
    field.select();
    return answer;
  }

  async function print() {
    const { blob } = await getFile(path("html"), { signal: ctx.signal });
    // Its own style sheet is out before parsing: the page's CSP would refuse it with an error.
    const html = (await blob.text()).replace(/<style>[^]*?<\/style>/, "");
    const page = new DOMParser().parseFromString(html, "text/html");
    if (ctx.left) return;
    box.close();
    const place = document.getElementById("print");
    fill(place, printable(page));
    place.lang = page.documentElement.lang;
    printTitle(page.title);
    const done = () => {
      fill(place);
      printTitle("");
    };
    addEventListener("afterprint", done, { once: true });
    window.print();
  }

  const box = menu("export", t("export"), [
    notesRow, originalRow, warning, button("copy", copy), button("md", () => save("md")), button("docx", () => save("docx")), button("print", print),
  ]);

  return {
    ...box,
    draw() {
      const s = session();
      notesRow.hidden = !s.notes.length;
      originalRow.hidden = !s.polished || !s.original?.length; // else it is the text itself
      warning.hidden = !s.sensitive;
    },
  };
}
