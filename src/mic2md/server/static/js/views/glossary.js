// The glossary, and which sections a summary gets.
import { ApiError, get, put, remove } from "../api.js";
import { fill, h } from "../dom.js";
import { dropDraft, mayDrop } from "../drafts.js";
import { problemText, textEditor } from "../editor.js";
import { t } from "../i18n.js";
import { focusHeading } from "../router.js";
import { pageTitle, toast } from "../shell.js";

const TYPES = ["meeting", "thoughts"];
const KEYS = ["glossary", ...TYPES.map((type) => `template:${type}`)];
const path = (type) => `/api/templates/${type}`;

export default {
  key: () => "",

  async mount(ctx) {
    pageTitle(t("glossary"));
    ctx.mayLeave = () => mayDrop(KEYS);
    const words = h("section", { class: "stack" });
    const templates = TYPES.map((type) => ({ type, el: h("section", { class: "stack" }) }));
    fill(ctx.el, h("div", { class: "head" }, h("h1", null, t("glossary"))), h("div", { class: "pair" }, words, h("div", { class: "stack big" }, templates.map(({ el }) => el))));
    await Promise.all([part(words, t("glossary_words"), drawGlossary), ...templates.map(({ type, el }) => part(el, t(`template_${type}`), (box) => drawTemplate(type, box)))]);

    /** A part of the page that can fail on its own. */
    async function part(el, title, draw) {
      const box = h("div", { class: "stack" }, h("p", { class: "dim", role: "status" }, t("loading")));
      fill(el, h("h2", null, title), box);
      try {
        await draw(box);
      } catch (error) {
        if (ctx.left) return;
        if (error.status === 401) throw error;
        fill(box, h("p", { class: "warn", role: "alert" }, problemText(error)), h("div", null, h("button", { type: "button", onclick: () => part(el, title, draw).then(() => focusHeading(ctx.el)) }, t("retry"))));
      }
    }

    async function drawGlossary(box) {
      const read = () => get("/api/glossary", { signal: ctx.signal });
      const base = await read();
      if (ctx.left) return;
      if (!base.editable) {
        dropDraft("glossary");
        return fill(box, h("p", { class: "note", id: "glossary-locked" }, t("glossary_locked")),
          h("label", null, t("glossary_label"), h("textarea", { id: "gloss", readonly: true, rows: 14, value: base.text })));
      }
      fill(box, textEditor({ key: "glossary", id: "gloss", label: t("glossary_label"), help: t("glossary_help"), rows: 14, base, textOf: (g) => g.text, read, stays: true,
        write: (text, from) => put("/api/glossary", { text, revision: from.revision }), done: () => {}, errors: { invalid: "glossary_invalid" } }).el);
    }

    async function drawTemplate(type, box) {
      const read = () => get(path(type), { signal: ctx.signal });
      const base = await read();
      if (ctx.left) return;
      const state = h("p", { class: "dim" });
      const problem = h("p", { class: "warn", role: "alert" });
      const back = h("button", { type: "button", id: `reset-${type}`, onclick: reset }, t("template_reset"));
      let now = base;
      function drawState(next) {
        now = next;
        state.textContent = t(now.builtin ? "template_builtin" : "template_own");
        problem.textContent = now.problem ? t("template_problem") : "";
        back.hidden = now.builtin && !now.problem;
      }
      const editor = () => textEditor({ key: `template:${type}`, id: `tpl-${type}`, label: t("template_label"), help: t("template_help"), rows: 12, base: now, textOf: (tpl) => tpl.text, read, stays: true,
        // The server has no revision for templates, so look just before.
        write: async (text, from) => {
          if ((await read()).text !== from.text) throw new ApiError(409, "conflict", "");
          return put(path(type), { text });
        }, done: drawState, errors: { invalid: "template_invalid" } }).el;
      const field = h("div");
      drawState(base);
      fill(field, editor());
      fill(box, state, problem, field, h("div", null, back));

      async function reset() {
        const old = now;
        if (!(await mayDrop([`template:${type}`]))) return;
        const show = (next) => {
          dropDraft(`template:${type}`);
          drawState(next);
          fill(field, editor());
          document.getElementById(`tpl-${type}`)?.focus({ preventScroll: true });
        };
        try {
          show(await remove(path(type)));
          toast(t("template_restored"), old.builtin ? {} : { action: { text: t("undo"), run: async () => {
            try {
              const next = await put(path(type), { text: old.text });
              if (!ctx.left) show(next);
              toast(t("template_back"));
            } catch (error) {
              toast(problemText(error));
            }
          } } });
        } catch (error) {
          if (!ctx.left) show(old);
          toast(problemText(error));
        }
      }
    }
  },
};
