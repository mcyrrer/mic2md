// New recording: the form, the live view, the processing steps and a failed recording.
import { errorText, get, post } from "../api.js";
import { fill, h, icon } from "../dom.js";
import { backendName, clock, marked, number } from "../format.js";
import { lang, t } from "../i18n.js";
import { askCloudConsent, withConsent } from "../process.js";
import { focusHeading, sessionHash } from "../router.js";
import * as shell from "../shell.js";
import { tagPicker } from "../tags.js";

const BARS = 48;
const RECORDING = "/api/recordings/current";

// Kept while the user looks at other pages.
const emptyForm = () => ({
  title: "", people: "", tags: [], sensitive: false, edited: false, event: null, // the chosen calendar event
  type: form?.type ?? "meeting", language: form?.language ?? null, device: form?.device ?? null,
});
let form = null;
let draft = ""; // the note being written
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

export default {
  key: () => "",

  async mount(ctx) {
    document.title = `${t("record")} – mic2md`;
    fill(ctx.el, h("p", { class: "dim", role: "status" }, t("loading")));
    const rec = await get(RECORDING, { signal: ctx.signal });
    shell.heard(rec);
    if (shell.ACTIVE.includes(rec.state)) followRecording(ctx, rec);
    else if (rec.state === "failed" && dismissed !== failureKey(rec)) showFailed(ctx, rec);
    else showForm(ctx);
    return { update() {} };
  },
};

/** Draw another stage of the page, with focus on its heading if the old focus went away. */
function stage(ctx, ...children) {
  const had = ctx.el.contains(document.activeElement);
  fill(ctx.el, ...children);
  if (had) focusHeading(ctx.el);
}

// ---------------------------------------------------------------- form

function showForm(ctx, message) {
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
    showType();
  });
  const language = select("f-lang", [["sv", t("lang_sv")], ["en", t("lang_en")]], form.language, (value) => {
    form.language = value;
    lastLanguage(value);
  });
  const mic = h("select", { id: "f-mic", "aria-describedby": "mic-help" }, h("option", { value: "" }, t("default_mic")));
  const micHelp = h("small", { id: "mic-help", role: "status" });
  const sensitive = h("input", { type: "checkbox", id: "f-sensitive", checked: form.sensitive, onchange: () => { form.sensitive = sensitive.checked; } });
  const start = h("button", { id: "start", class: "rec big-btn" }, t("start"));
  const problem = h("p", { class: "warn", role: "alert" }, message);

  const status = shell.currentStatus();
  const where = h("p", null, status && t(status.cloud ? "before_cloud" : "before_local", { backend: backendName(status) }));

  stage(ctx,
    h("div", { class: "head" }, h("h1", null, t("new_recording"))),
    h("div", { class: "cols" },
      h("form", { class: "form", id: "recform", novalidate: true, onsubmit: submit },
        calendar,
        h("div", { class: "field w" }, h("label", { for: "f-title" }, t("title")), title, titleHelp),
        peopleField, picker.el,
        h("label", null, t("filter_type"), type), h("label", null, t("language"), language),
        h("div", { class: "field w" }, h("label", { for: "f-mic" }, t("microphone")), mic, micHelp),
        h("label", { class: "ck w" }, sensitive, t("sensitive")),
        h("div", { class: "w stack" }, problem, h("div", null, start))),
      h("div", { class: "stack" }, h("h2", null, t("before_title")), h("p", null, t("before_tell")), h("p", null, t("before_saved")), where)));

  showType();
  loadDevices();
  loadCalendar();
  if (!status) get("/api/status", { signal: ctx.signal }).then((s) => {
    where.textContent = t(s.cloud ? "before_cloud" : "before_local", { backend: backendName(s) });
  }).catch(() => {});

  /** Thoughts have no participants and nothing to do with the calendar. */
  function showType() {
    const thoughts = form.type === "thoughts";
    peopleField.hidden = thoughts;
    calendar.hidden = thoughts || !calendar.childNodes.length;
    if (form.edited || !form.event) return;
    title.value = form.title = thoughts ? "" : form.event.title;
    titleHelp.textContent = thoughts ? "" : t("title_from_calendar");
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
      const radio = (event, text) => h("label", { class: "ck" }, h("input", {
        type: "radio", name: "event", checked: !!event && form.event?.title === event.title && form.event?.start === event.start,
        onchange: () => { form.edited = false; use(event); },
      }), h("span", null, text));
      fill(calendar, h("fieldset", null, h("legend", null, t("calendar_choose")),
        items.map((event) => radio(event, event.title || t("untitled"))), radio(null, t("calendar_none"))));
    }
    showType();
  }

  function use(event) {
    form.event = event;
    title.value = form.title = event?.title ?? "";
    people.value = form.people = event?.participants.join(", ") ?? "";
    titleHelp.textContent = event ? t("title_from_calendar") : "";
  }

  async function submit(e) {
    e.preventDefault();
    if (start.disabled || !picker.commit()) return;
    start.disabled = true;
    start.textContent = t("starting");
    problem.textContent = "";
    // Names from the calendar are sent as they are, since they may contain commas.
    const untouched = form.event && form.people === form.event.participants.join(", ");
    const body = {
      title: form.title.trim(),
      participants: form.type === "thoughts" ? [] : untouched ? form.event.participants : splitNames(form.people),
      type: form.type, language: form.language, device: form.device, tags: [...form.tags], sensitive: form.sensitive,
    };
    try {
      let allowed = false;
      if (body.sensitive) {
        const now = await get("/api/status");
        if (now.cloud && !(allowed = await askCloudConsent(now))) return;
      }
      const send = (allow_cloud) => post("/api/recordings", { ...body, allow_cloud });
      const rec = allowed ? await send(true) : await withConsent(send);
      if (!rec) return;
      form = emptyForm();
      draft = "";
      shell.heard(rec);
      if (!ctx.left) {
        followRecording(ctx, rec);
        scrollTo(0, 0);
      }
    } catch (error) {
      problem.textContent = error.code === "already_recording" ? t("already_recording") : error.message;
      if (error.code === "already_recording" && !ctx.left) {
        const now = await get(RECORDING).catch(() => null);
        if (now && !ctx.left && shell.ACTIVE.includes(now.state)) followRecording(ctx, now);
      }
    } finally {
      start.disabled = false;
      start.textContent = t("start");
    }
  }
}

// ---------------------------------------------------------------- recording

/** Show a recording in progress and keep it up to date from the event stream. */
function followRecording(ctx, first) {
  let rec = first;
  let view = null; // what is on screen: {name, update(what, data)}
  let clockBase = 0; // performance.now() when the recording was at 0 seconds
  let source = null;
  let over = false;
  let lostTimer = 0;
  let tries = 0;
  let lastNote = -1;
  const said = h("p", { class: "sr", role: "status" });
  const lost = h("p", { class: "note split", hidden: true }, t("reconnecting"));
  const content = h("div");
  stage(ctx, lost, content, said);

  const setClock = (elapsed) => { clockBase = performance.now() - elapsed * 1000; };
  const elapsed = () => (rec.state === "recording" ? (performance.now() - clockBase) / 1000 : rec.elapsed);

  function apply(next) {
    rec = { ...next, lines: [...next.lines], notes: [...next.notes], steps: [...next.steps] };
    setClock(rec.elapsed);
    lastNote = -1;
    show();
    view?.update("all");
  }

  /** Draw the page for the state, if it isn't there already. */
  function show() {
    if (over) return;
    shell.heard(rec);
    const name = { loading: "live", recording: "live", finishing: "steps", processing: "steps" }[rec.state];
    if (name) {
      if (view?.name !== name) {
        const had = ctx.el.contains(document.activeElement);
        view = name === "live" ? liveView() : stepsView();
        fill(content, view.el);
        view.update("all");
        if (had) focusHeading(content);
      }
      view.update("state");
      return;
    }
    end();
    if (rec.state === "failed") showFailed(ctx, rec);
    else if (rec.state === "done" && rec.session_id) {
      shell.toast(t("recording_done"));
      ctx.go(sessionHash(rec.session_id));
    } else showForm(ctx, t(rec.state === "done" ? "recording_empty" : "recording_gone"));
  }

  function end() {
    over = true;
    source?.close();
    clearTimeout(lostTimer);
  }

  function connected() {
    clearTimeout(lostTimer);
    lostTimer = 0;
    tries = 0;
    lost.hidden = true;
  }

  function connect() {
    if (over || ctx.left) return;
    source = new EventSource(`${RECORDING}/events`);
    source.onopen = connected;
    const on = (name, fn) => source.addEventListener(name, (e) => {
      if (over || e.data === undefined) return;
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
    on("step", (step) => {
      const old = rec.steps.find(({ name }) => name === step.name);
      if (old) Object.assign(old, step);
      else rec.steps.push(step);
      view?.update("step", step);
    });
    // The name "error" is shared by our own event, which has data, and a lost connection.
    source.addEventListener("error", (e) => {
      if (over) return;
      if (e.data !== undefined) {
        const data = JSON.parse(e.data);
        rec.error = data?.error ?? data;
        view?.update("error");
        return;
      }
      lostTimer ||= setTimeout(() => { lost.hidden = false; }, 1500);
      // The browser reconnects by itself unless the server answered with an error.
      if (source.readyState === EventSource.CLOSED) ctx.timeout(reopen, Math.min(5000, 500 * 2 ** tries++));
    });
  }

  async function reopen() {
    try {
      apply(await get(RECORDING, { signal: ctx.signal }));
    } catch {
      // connect() below finds out when the server is back
    }
    connect();
  }

  ctx.onLeave(end);
  apply(first);
  connect();

  function liveView() {
    const stopText = () => t("stop");
    const clockEl = h("div", { id: "clock", role: "timer" });
    const loading = h("p", { role: "status" });
    const stop = h("button", { id: "stop", type: "button", onclick: stopRecording }, stopText());
    const bars = Array.from({ length: BARS }, () => h("i"));
    const problem = h("p", { class: "note split warn", role: "alert", hidden: true });
    const lines = h("div");
    const partial = h("p", { class: "dim" });
    const live = h("div", { id: "live", tabindex: "0", role: "region", "aria-label": t("live_text") }, lines,
      h("div", { class: "tr", id: "partial" }, h("span", { class: "dim" }, t("now")), partial));
    const notes = h("div", { id: "notes" });
    const note = h("input", { id: "note", autocomplete: "off", maxlength: 2000, value: draft, oninput: () => { draft = note.value; } });
    const noteProblem = h("p", { class: "warn", role: "alert" });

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

    async function saveNote(e) {
      e.preventDefault();
      const text = note.value.trim();
      if (!text) return;
      noteProblem.textContent = "";
      const sent = note.value;
      try {
        await post(`${RECORDING}/notes`, { text }); // shown when it comes back as an event
        if (note.value === sent) note.value = draft = "";
      } catch (error) {
        noteProblem.textContent = `${t("note_failed")} ${error.message}`;
      }
    }

    async function stopRecording() {
      stop.disabled = true;
      stop.textContent = t("stopping");
      problem.hidden = true;
      const text = note.value.trim();
      try {
        // A note that is still being written is saved, as Ctrl+C does in the terminal.
        if (text) {
          await post(`${RECORDING}/notes`, { text }).then(() => { note.value = draft = ""; }, () => {
            shell.toast(t("note_lost", { text }), { keep: true });
          });
        }
        const next = await post(`${RECORDING}/stop`);
        if (!over && ["loading", "recording"].includes(rec.state)) apply(next);
      } catch (error) {
        if (error.code === "not_recording" && !over) return reopenNow();
        problem.textContent = `${t("stop_failed")} ${error.message}`;
        problem.hidden = false;
      } finally {
        stop.disabled = false;
        stop.textContent = stopText();
      }
    }

    async function reopenNow() {
      const now = await get(RECORDING, { signal: ctx.signal }).catch(() => null);
      if (now && !over) apply(now);
    }

    const tick = () => { clockEl.textContent = clock(elapsed()); };
    const stopTick = ctx.interval(() => (over || view?.name !== "live" ? stopTick() : tick()), 250);

    const update = {
      all() {
        fill(lines, rec.lines.map(lineRow));
        fill(notes, rec.notes.map((n) => row(n.at, n.text)));
        update.partial();
        update.error();
        tick();
        live.scrollTop = live.scrollHeight;
      },
      state() {
        loading.textContent = rec.state === "loading" ? t("loading_model") : "";
        tick();
      },
      partial: () => keepBottom(() => { partial.textContent = rec.partial ? `${rec.partial}…` : t("listening"); }),
      line: (line) => keepBottom(() => { lines.append(lineRow(line)); update.partial(); }),
      note: (n) => { notes.append(row(n.at, n.text)); },
      level,
      error() {
        problem.hidden = !rec.error;
        if (rec.error) problem.textContent = errorText(rec.error);
      },
    };

    return {
      name: "live",
      update: (what, data) => update[what]?.(data),
      el: h("div", null,
        h("div", { id: "stage" },
          h("div", { class: "head" }, h("div", { class: "stack tight" }, h("h1", null, rec.title || t("untitled")),
            (rec.tags.length > 0 || rec.sensitive) && h("p", { class: "row" }, rec.sensitive && [icon("lock"), t("sensitive_mark")], rec.tags.join(", ")),
            clockEl, loading), stop),
          h("div", { id: "bars", "aria-hidden": "true" }, bars)),
        problem,
        h("div", { class: "cols" },
          h("section", { class: "stack tight" }, h("h2", null, t("live_text")), live),
          h("section", { class: "stack" }, h("h2", null, t("own_notes")),
            h("form", { id: "noteform", class: "stack tight", onsubmit: saveNote }, h("label", null, t("new_note"), note), noteProblem,
              h("div", null, h("button", null, t("save_note")))),
            notes))),
    };
  }

  function stepsView() {
    const list = h("ul", { class: "steps" });
    const MARK = { done: "✓", running: "●", failed: "✕" };
    const row = ({ name, status, chars }) => h("li", { class: status }, h("span", { "aria-hidden": "true" }, MARK[status] ?? "○"),
      h("span", null, t(`step_${name}`), h("span", { class: "sr" }, `, ${t(`status_${status}`)}`),
        status === "running" && chars > 0 && h("small", null, ` ${t("chars", { n: number(chars) })}`),
        ["failed", "cancelled", "skipped"].includes(status) && h("small", { "aria-hidden": "true" }, ` ${t(`status_${status}`)}`)));
    const redraw = () => fill(list, row({ name: "last_words", status: rec.state === "finishing" ? "running" : "done" }), rec.steps.map(row));
    return {
      name: "steps",
      update(what, step) {
        if (what === "level" || what === "partial") return;
        redraw();
        // Say when a step begins or fails, not every batch of characters.
        const text = what === "step" ? `${t(`step_${step.name}`)}, ${t(`status_${step.status}`)}` : "";
        if (text && said.textContent !== text) said.textContent = text;
      },
      el: h("div", null, h("h1", null, t("processing_title")), list, h("p", { class: "dim" }, t("raw_saved"))),
    };
  }
}

// ---------------------------------------------------------------- failed

function showFailed(ctx, rec) {
  stage(ctx, h("div", { class: "stack" }, h("h1", null, t("recording_failed")),
    h("p", { class: "note warn", role: "alert" }, errorText(rec.error)),
    h("p", null, t(rec.session_id ? "recording_failed_text" : "recording_failed_empty")),
    h("div", { class: "row" },
      rec.session_id && h("a", { class: "btn pri", href: sessionHash(rec.session_id) }, t("open_saved")),
      h("button", { type: "button", id: "again", onclick: () => {
        dismissed = failureKey(rec);
        showForm(ctx);
      } }, t("new_recording")))));
}
