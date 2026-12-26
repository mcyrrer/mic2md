// New recording: the form, the wait for the model, the live view, the end and a failed recording.
import { errorText, get, post } from "../api.js";
import { fill, h, icon, keepFocus } from "../dom.js";
import { clock, destination, marked, number } from "../format.js";
import { lang, plural, t } from "../i18n.js";
import * as notes from "../notes.js";
import { askCloudConsent } from "../process.js";
import { focusHeading, sessionHash } from "../router.js";
import * as shell from "../shell.js";
import { tagPicker } from "../tags.js";

const BARS = 48;
const RECORDING = "/api/recordings/current";

// Kept while the user looks at other pages.
const emptyForm = () => ({
  title: "", people: "", tags: [], tagText: "", sensitive: false,
  edited: false, // the title or the names were typed here
  event: null, // the chosen calendar event
  noEvent: false, // "none of these" was chosen
  type: form?.type ?? "meeting", language: form?.language ?? null, device: form?.device ?? null,
  chosen: form?.chosen ?? {}, // {type, language}: chosen here, so the settings don't count
});
let form = null;
let starting = null; // promise of a message while a start is on its way
let dismissed = null; // the failed recording the user has already closed

const LANGUAGE_KEY = "mic2md.recording-language";
function lastLanguage(next) {
  try {
    if (next) localStorage.setItem(LANGUAGE_KEY, next);
    return localStorage.getItem(LANGUAGE_KEY);
  } catch {
    return null;
  }
}

const failureKey = (rec) => `${rec.session_id}|${errorText(rec.error)}`;
const splitNames = (text) => text.split(",").map((name) => name.trim()).filter(Boolean);
const namesOf = (event) => event.participants.join(", ");

export default {
  key: () => "",

  async mount(ctx) {
    shell.pageTitle(t("record"));
    fill(ctx.el, h("p", { class: "dim", role: "status" }, t("loading")));
    const page = { ctx, following: false };
    // Also one started in another tab, or here just before the page was drawn again.
    ctx.listen(window, "mic2md:recording", (e) => page.following || followRecording(page, e.detail));
    const rec = await shell.fetchRecording({ signal: ctx.signal });
    if (page.following) return {};
    if (shell.ACTIVE.includes(rec.state)) followRecording(page, rec);
    else if (rec.state === "failed" && dismissed !== failureKey(rec)) showFailed(page, rec);
    else showForm(page);
    return { update() {} };
  },
};

/** Draw another stage of the page, with focus on its heading if the old focus went away. */
function stage(ctx, ...children) {
  const had = ctx.el.contains(document.activeElement);
  fill(ctx.el, ...children);
  if (had) focusHeading(ctx.el);
}

const mb = (bytes) => number(Math.round(bytes / 1e6));

/** A bar for the bytes of a model. */
function downloadBar() {
  const bar = h("progress", { "aria-label": t("downloading") });
  const text = h("p", { class: "dim" });
  return {
    el: h("div", { class: "stack tight" }, bar, text),
    update({ done, total }) {
      if (total) Object.assign(bar, { max: total, value: done });
      text.textContent = total ? t("download_progress", { done: mb(done), total: mb(total) }) : t("download_size", { done: mb(done) });
    },
  };
}

// ---------------------------------------------------------------- form

/**
 * Start a recording. Resolves to a message for the form, "" if there is nothing to say. When it
 * works, the page hears about it from the shell, whichever page is up by then.
 */
async function startRecording(body, shown) {
  let status = shown;
  if (!status) {
    status = await shell.refreshStatus();
    if (!status) return t("status_unknown");
    if (status.cloud) return t("status_check"); // the form has only just said so
  }
  const send = (consent) => post("/api/recordings", { ...body, allow_cloud: false, use_llm: true, cloud_shown: status.cloud, ...consent });
  const ask = async () => ({ yes: { allow_cloud: true }, plain: { use_llm: false }, no: null })[await askCloudConsent(status, { plain: true })];
  try {
    let consent = {};
    if (body.sensitive && status.cloud && !(consent = await ask())) return "";
    let rec;
    try {
      rec = await send(consent);
    } catch (error) {
      if (error.code !== "cloud_consent_required") throw error;
      if (!(consent = await ask())) return "";
      rec = await send(consent);
    }
    form = emptyForm();
    shell.heard(rec);
    return "";
  } catch (error) {
    if (error.code === "cloud_changed") await shell.refreshStatus();
    if (error.code === "already_recording") await shell.fetchRecording().catch(() => {});
    return error.message;
  }
}

function showForm(page, message) {
  const { ctx } = page;
  form ??= emptyForm();
  form.language ??= lastLanguage() ?? lang;

  const title = h("input", { id: "f-title", maxlength: 200, autocomplete: "off", value: form.title, "aria-describedby": "title-help", oninput: () => {
    Object.assign(form, { title: title.value, edited: true });
    titleHelp.textContent = "";
  } });
  const titleHelp = h("small", { id: "title-help" });
  const people = h("input", { id: "f-people", autocomplete: "off", value: form.people, "aria-describedby": "people-help", oninput: () => {
    Object.assign(form, { people: people.value, edited: true });
  } });
  const peopleField = h("div", { class: "field w" }, h("label", { for: "f-people" }, t("participants")), people, h("small", { id: "people-help" }, t("participants_help")));
  const calendar = h("div", { class: "w", hidden: true });
  const picker = tagPicker({
    tags: form.tags,
    text: form.tagText,
    onText: (text) => { form.tagText = text; },
    signal: ctx.signal,
    search: async (q, limit, signal) => (await get(`/api/tags?${new URLSearchParams({ q, limit })}`, { signal })).items,
  });
  picker.el.classList.add("w");

  const select = (id, options, value, onchange) => {
    const el = h("select", { id, onchange: () => onchange(el.value) }, options.map(([v, text]) => h("option", { value: v }, text)));
    el.value = value;
    return el;
  };
  const type = select("f-type", [["meeting", t("type_meeting")], ["thoughts", t("type_thoughts")]], form.type, (value) => {
    form.type = value;
    form.chosen.type = true;
    showType();
  });
  const language = select("f-lang", [["sv", t("lang_sv")], ["en", t("lang_en")]], form.language, (value) => {
    form.language = value;
    form.chosen.language = true;
    lastLanguage(value);
    showModel();
  });
  const model = h("div", { class: "w", id: "model" });
  const mic = h("select", { id: "f-mic", "aria-describedby": "mic-help" }, h("option", { value: "" }, t("default_mic")));
  const micHelp = h("small", { id: "mic-help", role: "status" });
  const sensitive = h("input", { type: "checkbox", id: "f-sensitive", checked: form.sensitive, onchange: () => { form.sensitive = sensitive.checked; } });
  const start = h("button", { id: "start", class: "rec big-btn" }, t("start"));
  const problem = h("p", { class: "warn", role: "alert" }, message);

  // Where the text goes. `shown` is what this line says; the server refuses to start if it is wrong.
  let shown = null;
  const where = h("p", { id: "where" });
  function showWhere() {
    shown = shell.currentStatus();
    where.textContent = !shown ? t("mode_unknown") : t(shown.cloud ? "before_cloud" : "before_local", { backend: destination(shown) });
    where.className = shown && !shown.cloud ? "" : "warn";
  }
  ctx.listen(window, "mic2md:status", showWhere);
  showWhere();

  stage(ctx,
    h("div", { class: "head" }, h("h1", null, t("new_recording"))),
    h("div", { class: "cols" },
      h("form", { class: "form", id: "recform", novalidate: true, onsubmit: submit },
        calendar,
        h("div", { class: "field w" }, h("label", { for: "f-title" }, t("title")), title, titleHelp),
        peopleField, picker.el,
        h("label", null, t("filter_type"), type), h("label", null, t("language"), language), model,
        h("div", { class: "field w" }, h("label", { for: "f-mic" }, t("microphone")), mic, micHelp),
        h("label", { class: "ck w" }, sensitive, t("sensitive")),
        h("div", { class: "w stack" }, problem, h("div", null, start))),
      h("div", { class: "stack" }, h("h2", null, t("before_title")), h("p", null, t("before_tell")), h("p", null, t("before_saved")), where, h("p", null, h("a", { href: "#installningar" }, t("change_where"))))));

  showType();
  loadDefaults();
  loadDevices();
  loadCalendar();
  loadModels();
  if (starting) wait();

  /** Language and type from the settings, unless they were chosen here. */
  async function loadDefaults() {
    const saved = await get("/api/settings", { signal: ctx.signal }).catch(() => ({}));
    if (ctx.left) return;
    if (saved.type && !form.chosen.type) type.value = form.type = saved.type;
    // Without a saved one, the last one used here is a better guess than the program's default.
    if (saved.language && saved.sources?.language !== "default" && !form.chosen.language) language.value = form.language = saved.language;
    showType();
    showModel();
  }

  // The model for speech recognition is large, so say if it has to be fetched first.
  let models = [];
  let modelShown = ""; // the box is made anew only when it is another one: it has buttons
  let bar = null;

  async function loadModels() {
    for (;;) {
      try {
        models = (await get("/api/models", { signal: ctx.signal })).items;
      } catch {
        if (ctx.left) return;
      }
      showModel();
      if (!models.some((m) => m.download)) return;
      await ctx.sleep(700);
    }
  }

  async function modelCall(what) {
    const { language: code } = form;
    try {
      const answer = await post(`/api/models/${code}/${what}`);
      models = models.map((m) => (m.language === code ? answer : m));
      showModel();
      if (answer.download) loadModels().catch(() => {});
    } catch (error) {
      if (!ctx.left) problem.textContent = error.message;
    }
  }

  function showModel() {
    const now = models.find((m) => m.language === form.language);
    const kind = !now || now.downloaded ? "" : now.download ? "loading" : now.error ? "failed" : "missing";
    const key = kind && `${kind} ${now.language}`;
    if (key !== modelShown) {
      modelShown = key;
      const vars = kind && { language: t(`lang_${now.language}`).toLowerCase(), size: number(now.size_mb) };
      const button = (what, text) => h("button", { type: "button", id: "model-button", onclick: () => modelCall(what) }, t(text));
      bar = kind === "loading" ? downloadBar() : null;
      keepFocus(() => fill(model, kind && h("div", { class: "note stack" },
        kind === "failed" && h("p", { class: "warn", role: "alert" }, errorText(now.error)),
        h("p", null, t(kind === "loading" ? "model_loading" : "model_missing", vars)), bar?.el,
        h("div", null, kind === "loading" ? button("cancel", "cancel") : button("download", kind === "failed" ? "retry" : "model_download")))));
    }
    bar?.update(now.download);
  }

  /** Thoughts have no participants and nothing to do with the calendar. */
  function showType() {
    const thoughts = form.type === "thoughts";
    peopleField.hidden = thoughts;
    calendar.hidden = thoughts || !calendar.childNodes.length;
    if (!form.event) return;
    if (thoughts && form.title === form.event.title) setTitle("");
    else if (!thoughts && !form.title && !form.edited) setTitle(form.event.title);
    titleHelp.textContent = !thoughts && form.title && form.title === form.event.title ? t("title_from_calendar") : "";
  }

  function setTitle(text) {
    title.value = form.title = text;
  }

  async function loadDevices() {
    try {
      const { items } = await get("/api/devices", { signal: ctx.signal });
      if (!items.length) micHelp.textContent = t("no_mic");
      if (!items.some((d) => d.default)) mic.append(...items.map(option));
      else fill(mic, items.map(option)); // the default one is in the list
      const known = items.some((d) => String(d.id) === String(form.device));
      if (!known) form.device = null;
      mic.value = String(form.device ?? items.find((d) => d.default)?.id ?? "");
      mic.addEventListener("change", () => {
        // null follows the computer's default, also if it changes later
        const device = items.find((d) => String(d.id) === mic.value);
        form.device = !device || device.default ? null : device.id;
      });
    } catch {
      if (!ctx.left) micHelp.textContent = t("mic_error");
    }
  }
  const option = (d) => h("option", { value: d.id }, d.default ? t("mic_default_mark", { name: d.name }) : d.name);

  async function loadCalendar() {
    let answer;
    try {
      answer = await get("/api/calendar/current", { signal: ctx.signal });
    } catch {
      if (ctx.left) return;
      answer = { items: [], error: true };
    }
    const { items } = answer;
    if (answer.error) fill(calendar, h("small", null, t("calendar_error")));
    else if (items.length === 1 && !form.edited) use(items[0]);
    else if (items.length > 1) {
      const chosen = (event) => (event ? form.event?.title === event.title && form.event.start === event.start : form.noEvent);
      const radio = (event, text) => h("label", { class: "ck" }, h("input", { type: "radio", name: "event", checked: chosen(event), onchange: () => use(event) }), h("span", null, text));
      fill(calendar, h("fieldset", null, h("legend", null, t("calendar_choose")),
        items.map((event) => radio(event, event.title || t("untitled"))), radio(null, t("calendar_none"))));
    }
    showType();
  }

  /** Fill in from the calendar. What the user typed is never replaced. */
  function use(event) {
    const old = form.event;
    if (!form.title || form.title === old?.title) setTitle(event?.title ?? "");
    if (!form.people || (old && form.people === namesOf(old))) people.value = form.people = event ? namesOf(event) : "";
    Object.assign(form, { event, noEvent: !event });
    titleHelp.textContent = event && form.title === event.title ? t("title_from_calendar") : "";
  }

  /** Show that a start is on its way, and then what came of it. */
  async function wait() {
    // Not `disabled`, which would take the keyboard focus away.
    start.setAttribute("aria-disabled", "true");
    start.textContent = t("starting");
    problem.textContent = "";
    const said = await starting;
    if (ctx.left || page.following) return;
    start.removeAttribute("aria-disabled");
    start.textContent = t("start");
    problem.textContent = said;
  }

  function submit(e) {
    e.preventDefault();
    if (starting) return;
    if (!picker.commit()) {
      problem.textContent = t("tags_full");
      picker.focus();
      return;
    }
    // Names from the calendar are sent as they are, since they may contain commas.
    const untouched = form.event && form.people === namesOf(form.event);
    starting = startRecording({
      title: form.title.trim(),
      participants: form.type === "thoughts" ? [] : untouched ? form.event.participants : splitNames(form.people),
      type: form.type, language: form.language, device: form.device, tags: [...form.tags], sensitive: form.sensitive,
    }, shown).finally(() => { starting = null; });
    wait();
  }
}

// ---------------------------------------------------------------- recording

/** Show a recording in progress and keep it up to date from the event stream. */
function followRecording(page, first) {
  const { ctx } = page;
  page.following = true;
  let rec = first;
  let view = null; // what is on screen: {key, el, update(what, data)}
  let clockBase = 0; // performance.now() when the recording was at 0 seconds
  let source = null;
  let over = false;
  let lostTimer = 0;
  let tries = 0;
  let lastNote = -1;
  let hadSession = false; // the microphone has been on
  const lost = h("p", { class: "note split", hidden: true }, t("reconnecting"));
  const content = h("div");
  let refocus = ctx.el.contains(document.activeElement); // the first heading comes with show()
  stage(ctx, lost, content);

  const setClock = (elapsed) => { clockBase = performance.now() - elapsed * 1000; };
  const elapsed = () => (rec.state === "recording" ? (performance.now() - clockBase) / 1000 : rec.elapsed);

  function apply(next) {
    rec = { ...next, lines: [...next.lines], notes: [...next.notes] };
    setClock(rec.elapsed);
    lastNote = -1;
    show();
    view?.update("all");
  }

  /** Draw the page for the state, if it isn't there already. */
  function show() {
    if (over) return;
    shell.heard(rec);
    if (rec.state === "loading") hadSession = false; // maybe the next one
    hadSession ||= !!rec.session_id;
    const views = { loading: waitView, recording: liveView, finishing: endView };
    if (Object.hasOwn(views, rec.state)) {
      // Another recording may have begun while this tab was hidden: then everything is drawn anew.
      const key = JSON.stringify([rec.state, rec.session_id, rec.title, rec.tags, rec.sensitive, rec.use_llm]);
      if (view?.key !== key) {
        const had = refocus || content.contains(document.activeElement);
        refocus = false;
        view?.leave?.();
        view = { key, ...views[rec.state]() };
        fill(content, view.el);
        view.update("all");
        if (had) focusHeading(content);
      }
      view.update("state");
      return;
    }
    end();
    if (rec.state === "failed") showFailed(page, rec);
    else if (rec.state === "done" && rec.session_id) {
      shell.toast(t("recording_saved"));
      ctx.go(sessionHash(rec.session_id));
    } else showForm(page, t(rec.state !== "done" ? "recording_gone" : hadSession ? "recording_empty" : "recording_cancelled"));
  }

  function end() {
    over = true;
    page.following = false;
    disconnect();
    clearTimeout(lostTimer);
  }

  // Browsers allow few connections per server, so a tab nobody looks at gives its own back.
  ctx.listen(document, "visibilitychange", () => {
    if (over) return;
    if (document.hidden) {
      disconnect();
      connected();
    } else connect();
  });

  function disconnect() {
    source?.close();
    shell.setStreaming(false);
  }

  function connected() {
    clearTimeout(lostTimer);
    lostTimer = 0;
    tries = 0;
    lost.hidden = true;
  }

  function connect() {
    if (over || ctx.left || document.hidden) return;
    disconnect();
    source = new EventSource(`${RECORDING}/events`);
    source.onopen = () => {
      connected();
      shell.setStreaming(true);
    };
    const on = (name, fn) => source.addEventListener(name, (e) => {
      if (over) return;
      fn(JSON.parse(e.data), Number(e.lastEventId));
    });
    on("snapshot", apply);
    on("state", (data) => {
      const before = rec.state;
      Object.assign(rec, data);
      if (data.elapsed !== undefined) setClock(data.elapsed);
      else if (rec.state === "recording" && before !== "recording") setClock(0);
      else if (before === "recording" && rec.state !== "recording") rec.elapsed = (performance.now() - clockBase) / 1000;
      show();
    });
    on("partial", ({ text }) => { rec.partial = text; view?.update("partial"); });
    on("line", (line) => {
      if (rec.lines.some((old) => old.id === line.id)) return; // sent again after a reconnect
      rec.lines.push(line);
      rec.partial = "";
      view?.update("line", line);
    });
    on("note", (note, id) => {
      if (id && id <= lastNote) return;
      lastNote = id || lastNote;
      rec.notes.push(note);
      view?.update("note", note);
    });
    on("level", (data) => view?.update("level", data));
    on("download", (progress) => {
      rec.download = progress;
      view?.update("download");
    });
    on("problem", (data) => {
      rec.error = data;
      view?.update("problem");
    });
    source.onerror = () => {
      if (over) return;
      shell.setStreaming(false);
      lostTimer ||= setTimeout(() => { lost.hidden = false; }, 1500);
      // The browser reconnects by itself unless the server answered with an error.
      if (source.readyState === EventSource.CLOSED) ctx.timeout(reopen, Math.min(5000, 500 * 2 ** tries++));
    };
  }

  async function reopen() {
    try {
      const now = await shell.fetchRecording({ signal: ctx.signal });
      if (!over) apply(now);
    } catch {
      // connect() below finds out when the server is back
    }
    connect();
  }

  ctx.onLeave(end);
  apply(first);
  connect();

  /** Stop, also while the model loads. `button` tells that it is on its way. */
  async function stopRecording(button, problem, waiting) {
    if (button.getAttribute("aria-disabled")) return;
    const text = button.textContent;
    // Not `disabled`, which would take the keyboard focus away.
    button.setAttribute("aria-disabled", "true");
    button.textContent = waiting;
    problem.hidden = true;
    try {
      // A note that is still being written is saved, as Ctrl+C does in the terminal.
      const next = await notes.sendAll(() => post(`${RECORDING}/stop`));
      if (!over && shell.LIVE.includes(rec.state)) apply(next);
    } catch (error) {
      if (error.code === "not_recording" && !over) {
        const now = await shell.fetchRecording({ signal: ctx.signal }).catch(() => null);
        if (now && !over) apply(now);
      } else {
        problem.textContent = `${t("stop_failed")} ${error.message}`;
        problem.hidden = false;
      }
    } finally {
      button.removeAttribute("aria-disabled");
      button.textContent = text;
    }
  }

  /** Before the microphone is on. It must not look like a recording. */
  function waitView() {
    const text = h("p", { role: "status" });
    const place = h("div");
    const problem = h("p", { class: "warn", role: "alert", hidden: true });
    const cancel = h("button", { id: "cancel", type: "button", onclick: () => stopRecording(cancel, problem, t("cancelling")) }, t("cancel"));
    let bar = null;
    const update = () => {
      const key = t(rec.download ? "downloading" : "loading_model");
      if (text.textContent !== key) text.textContent = key;
      if (!!bar !== !!rec.download) {
        bar = rec.download ? downloadBar() : null;
        fill(place, bar?.el);
      }
      bar?.update(rec.download);
    };
    return {
      update,
      el: h("div", { id: "waiting", class: "stack" }, h("h1", null, t("wait_title")), rec.title && h("p", null, rec.title),
        text, place, problem, h("div", null, cancel)),
    };
  }

  /** The microphone is off, and the last words are on their way; or the start is being cancelled. */
  function endView() {
    const problem = h("p", { class: "note warn", role: "alert", hidden: true });
    return {
      update() {
        problem.hidden = !rec.error;
        if (rec.error) problem.textContent = errorText(rec.error);
      },
      el: rec.session_id
        ? h("div", { class: "stack" }, h("h1", null, t("finishing_title")), h("p", { role: "status" }, t("finishing_text")), problem)
        : h("div", { class: "stack" }, h("h1", null, t("cancelling")), problem),
    };
  }

  function liveView() {
    let drawn = false;
    const clockEl = h("div", { id: "clock", role: "timer" });
    const stop = h("button", { id: "stop", type: "button", onclick: () => stopRecording(stop, problem, t("stopping")) }, t(rec.use_llm ? "stop" : "stop_plain"));
    const missing = h("p", { class: "note split", role: "status", hidden: true });
    const bars = Array.from({ length: BARS }, () => h("i"));
    const problem = h("p", { class: "note split warn", role: "alert", hidden: true });
    const lines = h("div");
    const partial = h("p", { class: "dim" });
    const live = h("div", { id: "live", tabindex: "0", role: "region", "aria-label": t("live_text") }, lines,
      h("div", { class: "tr", id: "partial" }, h("span", { class: "dim" }, t("now")), partial));
    const noteList = h("div", { id: "notes" });
    const note = h("input", { id: "note", autocomplete: "off", maxlength: 2000, value: notes.getDraft(), oninput: () => notes.setDraft(note.value) });
    const noteProblem = h("p", { class: "warn", role: "alert" });
    const leave = notes.useField({
      show: (text) => { if (note.value !== text) note.value = text; },
      problem: (text) => { noteProblem.textContent = text; },
    });
    ctx.onLeave(leave);

    const row = (at, ...text) => h("div", { class: "tr" }, h("span", { class: "ts" }, clock(at)), h("p", null, text));
    const lineRow = (line) => row(line.at, marked(line));

    /** Change the text and stay at the bottom, unless the user has scrolled up to read. */
    function keepBottom(change) {
      const atBottom = live.scrollHeight - live.scrollTop - live.clientHeight < 40;
      change();
      if (atBottom) live.scrollTop = live.scrollHeight;
    }

    const calm = matchMedia("(prefers-reduced-motion: reduce)");
    let lastLevel = 0;
    function level({ level: rms, speaking }) {
      const now = performance.now();
      if (calm.matches && now - lastLevel < 1000) return;
      lastLevel = now;
      // Loudness on a log scale, -60 to 0 dBFS, as in the terminal.
      const share = rms > 0 ? Math.min(1, Math.max(0, 1 + (20 * Math.log10(rms)) / 60)) : 0;
      for (let i = 0; i < BARS - 1; i++) {
        bars[i].style.height = bars[i + 1].style.height;
        bars[i].className = bars[i + 1].className;
      }
      bars[BARS - 1].style.height = `${6 + 94 * share}%`;
      bars[BARS - 1].className = speaking ? "on" : "";
    }

    function sendNote(e) {
      e.preventDefault();
      notes.send();
    }

    const tick = () => { clockEl.textContent = clock(elapsed()); };
    const stopTick = ctx.interval(() => (over || view?.el !== el ? stopTick() : tick()), 250);

    const update = {
      all() {
        const change = () => fill(lines, rec.lines.map(lineRow));
        const { scrollTop } = live;
        if (!drawn) change();
        else keepBottom(change);
        if (drawn && live.scrollHeight - live.scrollTop - live.clientHeight >= 40) live.scrollTop = scrollTop;
        fill(noteList, rec.notes.map((n) => row(n.at, n.text)));
        update.partial();
        update.problem();
        tick();
        if (!drawn) live.scrollTop = live.scrollHeight;
        drawn = true;
      },
      state() {
        missing.hidden = !rec.missing;
        if (rec.missing) missing.textContent = `${plural("missing", rec.missing)} ${t("missing_retry")}`;
        update.problem(); // a microphone that came back
        tick();
      },
      partial: () => keepBottom(() => { partial.textContent = rec.partial ? `${rec.partial}…` : t("listening"); }),
      line: (line) => keepBottom(() => { lines.append(lineRow(line)); update.partial(); }),
      note: (n) => { noteList.append(row(n.at, n.text)); },
      level,
      problem() {
        problem.hidden = !rec.error;
        // The server goes on trying to open the microphone while the recording lasts.
        if (rec.error) problem.textContent = rec.error.code === "mic" ? t("mic_retrying") : errorText(rec.error);
      },
    };

    const el = h("div", null,
        h("div", { id: "stage" },
          h("div", { class: "head" }, h("div", { class: "stack tight" }, h("h1", null, rec.title || t("untitled")),
            (rec.tags.length > 0 || rec.sensitive) && h("p", { class: "row" }, rec.sensitive && h("span", { class: "row" }, icon("lock"), t("sensitive_mark")),
              rec.tags.length > 0 && h("span", null, rec.tags.join(", "))),
            clockEl), stop),
          h("div", { id: "bars", "aria-hidden": "true" }, bars)),
        problem, missing,
        h("div", { class: "cols notes-first" },
          h("section", { class: "stack" }, h("h2", null, t("own_notes")),
            h("form", { id: "noteform", class: "stack tight", onsubmit: sendNote }, h("label", null, t("new_note"), note), noteProblem,
              h("div", null, h("button", null, t("save_note")))),
            noteList),
          h("section", { class: "stack tight" }, h("h2", null, t("live_text")), live)));
    return { leave, el, update: (what, data) => update[what]?.(data) };
  }
}

// ---------------------------------------------------------------- failed

/** After a problem with the disk, the text in the page may be all there is. */
function unsavedText(rec) {
  if (rec.error?.code !== "disk" || !(rec.lines.length || rec.notes.length)) return null;
  const text = h("textarea", { id: "unsaved", readonly: true, rows: 10 });
  const stamp = ({ at }) => (at === null ? "" : `[${clock(at)}] `);
  text.value = [...rec.lines.map((line) => [line.at, stamp(line) + line.text]),
    ...rec.notes.map((note) => [note.at, `${stamp(note)}${t("note_mark")}: ${note.text}`])]
    .sort(([a], [b]) => (a ?? 0) - (b ?? 0)).map(([, row]) => row).join("\n");
  return h("label", null, t("unsaved_text"), text);
}

function showFailed(page, rec) {
  const { ctx } = page;
  const heard = rec.session_id || rec.lines.length > 0 || rec.notes.length > 0;
  const saved = !heard ? null : rec.error?.code === "disk" ? "recording_failed_disk" : rec.session_id ? "recording_failed_text" : "recording_failed_empty";
  stage(ctx, h("div", { class: "stack" }, h("h1", null, t(heard ? "recording_failed" : "recording_not_started")),
    h("p", { class: "note warn", role: "alert" }, errorText(rec.error)),
    saved && h("p", null, t(saved)),
    rec.missing > 0 && h("p", null, plural("missing", rec.missing)),
    unsavedText(rec),
    h("div", { class: "row" },
      rec.session_id && h("a", { class: "btn pri", href: sessionHash(rec.session_id) }, t("open_saved")),
      h("button", { type: "button", id: "again", onclick: () => {
        dismissed = failureKey(rec);
        showForm(page);
      } }, t("new_recording")))));
}
