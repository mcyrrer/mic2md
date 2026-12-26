// The settings, saved one by one as they are changed; what is missing before everything works; and
// the API key. The terminal uses the same settings.
import { errorText, get, patch, post, rotateKey } from "../api.js";
import { ask } from "../dialog.js";
import { fill, h, keepFocus } from "../dom.js";
import { problemText } from "../editor.js";
import { destination, number, numberText, parseNumber } from "../format.js";
import { forgetLanguage, known, setLanguage, t } from "../i18n.js";
import { currentStatus, pageTitle, refreshStatus, toast } from "../shell.js";

const LOCAL = ["localhost", "127.0.0.1", "[::1]", "0.0.0.0", "[::]"];
const MB = 1e6;

/** The same rule as `llm.leaves_machine`. The server has the last word: see `status.cloud`. */
function leaves({ backend, llm_model_ollama: model, ollama_url: url }) {
  if (backend !== "ollama") return true;
  if (/[:-]cloud$/i.test(model ?? "")) return true;
  return !URL.canParse(url) || !LOCAL.includes(new URL(url).hostname);
}

export default {
  key: () => "",

  async mount(ctx) {
    pageTitle(t("settings"));
    let now = await get("/api/settings", { signal: ctx.signal });
    const fields = []; // {update()}: shows the value that applies
    let saving = Promise.resolve();
    let asking = false; // for the speech recognition models
    let askAgain = false;

    const llm = h("div", { class: "note stack tight", id: "s-where" });
    const status = h("section", { class: "set", id: "problems", "aria-labelledby": "problems-title", hidden: true });

    // ---------------------------------------------------------------- one setting

    /** Save, one change at a time. Resolves to why it wasn't, "" if it was, or null if the user said no. */
    function save(changes) {
      const mine = saving.then(async () => {
        const next = { ...now, ...changes };
        const about = ["backend", "llm_model_ollama"].some((name) => name in changes && changes[name] !== now[name]);
        if (about && leaves(next) && !(await confirmCloud(next))) return null;
        try {
          now = await patch("/api/settings", changes);
        } catch (error) {
          return problemText(error, { invalid: "set_invalid" });
        }
        if (!ctx.left) {
          fields.forEach((field) => field.update());
          drawModels();
        }
        refreshStatus();
        return "";
      });
      saving = mine.catch(() => {});
      return mine;
    }

    async function confirmCloud(next) {
      const to = destination({ backend: next.backend, model: next[`llm_model_${next.backend}`], cloud: true });
      const answer = await ask(t("cloud_title", { backend: to }), [t("cloud_text", { backend: to }), next.backend === "copilot" && t("copilot_text"), t("cloud_sensitive")].filter(Boolean),
        [["", t("cancel"), "pri"], ["yes", t("cloud_yes")]]);
      return answer === "yes";
    }

    /** A label, a control and what happened. `control(id, change)` makes {el, show(value)}. */
    function field(name, control, { help = known(`set_${name}_help`), shown = (value) => String(value), wide = false } = {}) {
      const id = `s-${name}`;
      const label = t(`set_${name}`);
      const why = now.locked[name];
      if (why) {
        const value = h("p", { class: "value" });
        fields.push({ update: () => { value.textContent = now[name] === null ? t("set_default") : shown(now[name]); } });
        fields.at(-1).update();
        return h("div", { class: wide ? "field w" : "field", id: `${id}-locked` }, h("b", null, label), value,
          h("small", null, t(`locked_${why}`), why === "key" && [" ", h("code", null, `mic2md settings set ${name} …`)]));
      }
      const said = h("small", { id: `${id}-said`, role: "status" });
      const problem = h("small", { class: "warn", role: "alert" });
      let unsaved = false; // what is in the field isn't saved, or not yet
      const { el, show, check = false } = control(id, async (value) => {
        said.textContent = problem.textContent = "";
        unsaved = value !== now[name];
        if (!unsaved) return;
        const wrong = value === undefined ? t("set_invalid") : await save({ [name]: value });
        if (ctx.left) return;
        if (wrong === "") said.textContent = t("saved");
        unsaved = !!wrong && el.tagName === "INPUT" && !check; // what was typed stays
        if (!unsaved && (wrong !== "" || document.activeElement !== el)) show(now[name]);
        problem.textContent = wrong ?? "";
      });
      el.setAttribute("aria-describedby", `${id}-help ${id}-said`);
      fields.push({ update: () => unsaved || document.activeElement === el && el.tagName === "INPUT" && !check || show(now[name]) });
      show(now[name]);
      // What happened is told beside the label: a new line would move what the user is about to click.
      return h("div", { class: wide ? "field w" : "field" }, h("div", { class: "row told" }, check ? h("label", { class: "ck" }, el, label) : h("label", { for: id }, label), said, problem),
        !check && el, h("small", { id: `${id}-help` }, help));
    }

    /** Values are texts; "" stands for null, the default. */
    const select = (options) => (id, change) => {
      const el = h("select", { id, onchange: () => change(el.value || null) });
      return { el, show(value) {
        const all = options(value);
        fill(el, all.map(([v, text]) => h("option", { value: v }, text)));
        el.value = value ?? "";
      } };
    };
    const check = (id, change) => {
      const el = h("input", { type: "checkbox", id, onchange: () => change(el.checked) });
      return { el, check: true, show: (value) => { el.checked = value; } };
    };
    const input = ({ placeholder = () => "", parse = (text) => text, format = String, ...attrs } = {}) => (id, change) => {
      const el = h("input", { id, autocomplete: "off", spellcheck: "false", autocapitalize: "off", ...attrs, onchange: () => {
        const text = el.value.trim();
        change(text ? parse(text) : null);
      } });
      return { el, show(value) {
        el.value = value === null ? "" : format(value);
        el.placeholder = placeholder();
      } };
    };
    const numeric = { inputmode: "decimal", parse: parseNumber, format: numberText, placeholder: () => t("set_default") };
    const choices = (name, text) => () => now.choices[name].map((value) => [value, text(value)]);
    const languageName = (code) => t(`lang_${code}`);
    const typeName = (type) => t(`type_${type}`);
    const backendName = (backend) => known(`backend_${backend}`) ?? backend;
    const flag = { shown: (value) => t(value ? "yes" : "no") };

    // ---------------------------------------------------------------- the parts

    const modelFields = Object.fromEntries(now.choices.backend.map((backend) => {
      const usual = () => (currentStatus()?.backend === backend && now[`llm_model_${backend}`] === null && currentStatus().model) || "";
      return [backend, field(`llm_model_${backend}`, input({ maxlength: 200, placeholder: () => (usual() ? t("set_default_is", { value: usual() }) : t("set_default")) }), { help: t("set_llm_model_help") })];
    }));
    const url = field("ollama_url", input({ maxlength: 500 }), { wide: true });
    fields.push({ update() {
      for (const [backend, el] of Object.entries(modelFields)) el.hidden = now.backend !== backend;
      url.hidden = now.backend !== "ollama";
    } });

    // The microphones that are connected; the one in the settings may not be.
    let devices = [];
    const device = field("device", select((value) => {
      const names = [...new Set(devices.map((d) => d.name))];
      const away = value !== null && !names.includes(value);
      return [["", t("default_mic")], ...names.map((name) => [name, name]), ...(away ? [[value, value]] : [])];
    }), { wide: true });

    const speech = { en: h("div", { id: "model-en" }), sv: h("div", { id: "model-sv" }) };
    const whisper = (language) => h("div", { class: "stack tight" },
      field(`whisper_model_${language}`, select(() => [["", t("set_default")], ...now.choices[`whisper_model_${language}`].map((size) => [size, size])])), speech[language]);

    const part = (id, title, help, ...content) => h("section", { class: "set", "aria-labelledby": `${id}-title` },
      h("div", { class: "stack tight" }, h("h2", { id: `${id}-title` }, t(title)), help && h("p", { class: "dim" }, t(help))), h("div", { class: "form" }, content));

    const settingsProblems = h("div");
    fields.push({ update: drawProblems });
    fill(ctx.el, h("div", { class: "head" }, h("div", { class: "stack tight" }, h("h1", null, t("settings")), h("p", { class: "dim" }, t("settings_help")))),
      settingsProblems, status,
      part("text", "set_text", "set_text_help", field("backend", select(choices("backend", backendName)), { shown: backendName, wide: true }),
        h("div", { class: "w" }, llm), h("div", { class: "w" }, Object.values(modelFields)), url),
      part("rec", "set_rec", "set_rec_help", field("language", select(choices("language", languageName)), { shown: languageName }), field("type", select(choices("type", typeName)), { shown: typeName }),
        device, whisper("sv"), whisper("en"), h("div", { class: "w" }, field("calendar", check, flag)),
        h("details", { class: "w", id: "fine" }, h("summary", null, t("set_fine")), h("div", { class: "form" },
          field("vad", select(choices("vad", (value) => t(`vad_${value}`))), { shown: (value) => t(`vad_${value}`) }), field("threshold", input(numeric), { shown: numberText }),
          field("silence_ms", input(numeric), { shown: numberText }), field("beam_size", input(numeric), { shown: numberText })))),
      part("privacy", "set_privacy", null, h("div", { class: "w" }, field("keep_raw", check, flag)), h("p", { class: "w" }, t("set_privacy_text"))),
      part("look", "set_look", null, field("ui_language", (id, change) => {
        const made = select(() => [["", t("ui_browser")], ["sv", "Svenska"], ["en", "English"]])(id, async (value) => {
          await change(value);
          if (ctx.left || now.ui_language !== value) return;
          forgetLanguage(); // the choice made with the button in the menu
          if (value) setLanguage(value, { remember: false });
          await ctx.router.again({ focus: false });
          document.getElementById(id)?.focus({ preventScroll: true });
        });
        return made;
      }, { shown: languageName, wide: true }), themeField()),
      part("api", "set_api", "set_api_help", keyPart()));

    /** Kept in this browser (js/theme.js), not in the settings file. */
    function themeField() {
      const el = h("select", { id: "s-theme", "aria-describedby": "s-theme-help", onchange: () => globalThis.theme.set(el.value || null) },
        ["", "light", "dark"].map((value) => h("option", { value }, t(`theme_${value || "auto"}`))));
      const show = () => { el.value = globalThis.theme.get() ?? ""; };
      show();
      ctx.listen(window, "mic2md:theme", show);
      return h("div", { class: "field w" }, h("label", { for: "s-theme" }, t("set_theme")), el, h("small", { id: "s-theme-help" }, t("set_theme_help")));
    }

    fields.forEach((one) => one.update());
    ctx.listen(window, "mic2md:status", () => {
      fields.forEach((one) => one.update()); // the default model is in the status
      drawStatus();
    });
    drawStatus();
    refreshStatus();
    loadDevices();
    drawModels();

    // ---------------------------------------------------------------- what is known now

    async function loadDevices() {
      devices = (await get("/api/devices", { signal: ctx.signal }).catch(() => ({ items: [] }))).items;
      if (!ctx.left) fields.forEach((one) => one.update());
    }

    /** Where text goes now, and what is missing. */
    function drawStatus() {
      const s = currentStatus();
      const cloud = !s || s.cloud;
      fill(llm, h("p", { class: cloud ? "warn" : "" }, !s ? t("mode_unknown") : t(cloud ? "now_cloud" : "now_local", { backend: destination(s) })),
        cloud && s && h("p", null, t("now_cloud_text")), s?.backend === "copilot" && h("p", null, t("copilot_text")));
      const problems = (s?.problems ?? []).filter(({ code }) => code !== "settings_invalid"); // told in full above
      status.hidden = !problems.length;
      keepFocus(() => fill(status, problems.length > 0 && [
        h("div", { class: "stack tight" }, h("h2", { id: "problems-title" }, t("problems_title")), h("p", { class: "dim" }, t("problems_help"))),
        h("div", { class: "stack" }, h("ul", { class: "plain" }, problems.map((p) => h("li", { "data-code": p.code }, problemLine(p)))),
          h("div", null, h("button", { type: "button", id: "check-again", onclick: async () => {
            await refreshStatus();
            loadDevices();
            if (!ctx.left) toast(t("checked"));
          } }, t("check_again"))))]));
    }

    function problemLine({ code, message, data }) {
      const vars = { ...data, language: data.language && t(`lang_${data.language}`).toLowerCase() };
      return known(`problem_${code}`, vars) ?? errorText({ code, message }, vars);
    }

    /** What in settings.json isn't used. */
    function drawProblems() {
      const line = ({ key, message }) => h("li", null, key ? t("file_problem", { name: known(`set_${key}`) ?? key, key }) : t("file_unreadable"), " ", h("small", { lang: "en" }, message));
      fill(settingsProblems, now.problems.length > 0 && h("div", { class: "note stack tight", id: "file-problems" }, h("h2", null, t("file_title")), h("ul", { class: "plain" }, now.problems.map(line))));
    }

    // ---------------------------------------------------------------- speech recognition models

    async function drawModels() {
      askAgain = true;
      if (asking) return;
      asking = true;
      try {
        while (askAgain) {
          askAgain = false;
          const { items } = await get("/api/models", { signal: ctx.signal });
          keepFocus(() => items.forEach(drawModel));
          if (items.some((m) => m.download)) {
            await ctx.sleep(700);
            askAgain = true;
          }
        }
      } catch {
        // shown again after the next change
      }
      asking = false;
    }

    function drawModel(m) {
      const { language, name, size_mb: size, downloaded, download, error } = m;
      const call = (what) => async () => {
        try {
          await post(`/api/models/${language}/${what}`);
        } catch (failure) {
          if (!ctx.left) toast(failure.message);
        }
        if (!ctx.left) drawModels();
      };
      const button = (what, text) => h("button", { type: "button", id: `model-${language}-button`, onclick: call(what) }, t(text), h("span", { class: "sr" }, ` ${name}`));
      const mb = (n) => number(Math.round(n / MB));
      const box = speech[language];
      const key = JSON.stringify([name, downloaded, !!download, error]);
      if (box.dataset.key !== key) {
        box.dataset.key = key;
        fill(box, h("div", { class: "stack tight" }, error && !download && h("small", { class: "warn", role: "alert" }, errorText(error)),
          h("small", { role: "status" }, download ? t("model_fetching", { name }) : t(downloaded ? "model_here" : "model_away", { name, size: number(size) })),
          download && [h("progress", { "aria-label": t("downloading") }), h("small")],
          !downloaded && h("div", null, download ? button("cancel", "cancel") : button("download", error ? "retry" : "model_download"))));
      }
      if (!download) return;
      const { done, total } = download;
      if (total) Object.assign(box.querySelector("progress"), { max: total, value: done });
      box.querySelector("progress + small").textContent = total ? t("download_progress", { done: mb(done), total: mb(total) }) : t("download_size", { done: mb(done) });
    }

    // ---------------------------------------------------------------- the key

    function keyPart() {
      const said = h("p", { role: "status", id: "key-said" });
      const problem = h("p", { class: "warn", role: "alert" });
      let busy = false;
      return h("div", { class: "w stack" }, h("p", null, h("code", null, `${location.origin}/api`)), h("p", null, t("key_text")),
        h("p", null, t("key_where"), " ", h("code", null, "~/.config/mic2md/api-key")), said, problem,
        h("div", null, h("button", { type: "button", id: "rotate", onclick: async () => {
          if (busy) return;
          const yes = await ask(t("key_title"), [t("key_warn"), t("key_stay")], [["", t("cancel"), "pri"], ["yes", t("key_new")]]);
          if (yes !== "yes" || ctx.left) return;
          busy = true;
          said.textContent = problem.textContent = "";
          try {
            await rotateKey();
            said.textContent = t("key_done");
          } catch (error) {
            problem.textContent = problemText(error, { locked: "key_locked" });
          }
          busy = false;
        } }, t("key_new"))));
    }
  },
};
