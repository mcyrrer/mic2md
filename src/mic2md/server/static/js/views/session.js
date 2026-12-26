import { actionList } from "../actions.js";
import { get, sessionPath } from "../api.js";
import { fill, h, icon, keepFocus, serverHtml } from "../dom.js";
import { clock, day, duration, failedText, marked, time } from "../format.js";
import { plural, t } from "../i18n.js";
import { followJob, isBusy, jobMessage, jobProgress, retrySession, stepsFor } from "../process.js";
import { findPlace, highlight, take } from "../place.js";
import { overviewHash, sessionHash } from "../router.js";
import { newId, sessionTools } from "../session-tools.js";
import { currentRecording, pageTitle, recordingNotice, refreshJobs, toast } from "../shell.js";
import { timeline } from "../timeline.js";

const TABS = [
  ["sammanfattning", "tab_summary"], ["putsad", "tab_polished"], ["original", "tab_original"], ["anteckningar", "tab_notes"],
];

export default {
  key: ({ id }) => id,

  async mount(ctx, params) {
    pageTitle("");
    if (newId(params.id) !== params.id) return ctx.go(sessionHash(newId(params.id), params.tab, params.at));
    fill(ctx.el, h("p", { class: "dim", role: "status" }, t("loading")));
    let session = await get(sessionPath(params.id), { signal: ctx.signal });
    let { tab, at } = params;
    let retry = ""; // why the last try gave nothing, if the session can't tell
    let gone = null; // id of a job that has stopped, whatever the session says
    let following = false;
    let place = take(params.id, params.tab); // the search hit that led here
    let changes = 0; // that were made here
    const progress = jobProgress();
    let asked = 0; // for the session; only the newest answer counts
    const live = () => currentRecording()?.session_id === session.id;
    const tools = sessionTools(ctx, {
      session: () => session, live, redraw: draw, process: run,
      changed(next) {
        asked++;
        session = next;
        draw();
        refreshJobs();
      },
    });

    const head = h("div");
    const notice = h("div");
    const edited = h("p", { id: "edited", class: "note split warn", role: "status", hidden: true });
    const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": t("session_tabs") });
    const panel = h("div", { class: "panel", role: "tabpanel", id: "panel", tabindex: "0" });
    const line = timeline(ctx, { again: focusLine });
    fill(ctx.el, head, tools.form, tools.note, edited, notice, line.el, tabs, panel);
    const actions = actionList(ctx, { id: session.id, language: session.language, people: session.participants, timeLink: when, stale: reload, changed({ revision, action }) {
      changes++;
      Object.assign(session, { revision, actions: session.actions.map((old) => (old.n === action.n ? action : old)) });
      line.update(session, { tab: shown(), at });
    } });

    // Decisions and actions are in that tab, too.
    const inSummary = (s) => s.has_summary || s.actions.length > 0 || s.decisions.length > 0;
    const shown = () => tab ?? (inSummary(session) ? "sammanfattning" : session.polished ? "putsad" : "original");

    function draw() {
      const s = session;
      const title = s.title || t(s.sensitive ? "private_title" : "untitled");
      // The browser's tab and history count as lists: no sensitive title there.
      pageTitle(s.sensitive ? t("private_title") : title);
      const about = [`${day(s.started)} ${time(s.started)}`, s.duration !== null && duration(s.duration),
        s.type === "thoughts" && t("type_thoughts").toLowerCase()].filter(Boolean).join(", ");
      keepFocus(() => {
        fill(head, h("div", { class: "head" }, h("div", { class: "stack tight" }, h("h1", { id: "title" }, title),
          h("p", { class: "dim" }, about, s.participants.length > 0 && `. ${s.participants.join(", ")}`),
          (s.tags.length > 0 || s.sensitive) && h("div", { class: "row" },
            // A link would put a sensitive session's tag in the address and the history.
            s.tags.map((tag) => (s.sensitive ? h("span", { class: "tag" }, tag) : h("a", { class: "tag", href: overviewHash({ tag }) }, tag))),
            s.sensitive && h("span", { class: "tag" }, icon("lock"), t("sensitive_mark")))), tools.bar));
        drawNotice();
        drawTabs();
        actions.update(s.actions, s.revision);
        drawPanel();
      });
    }

    function drawNotice() {
      tools.draw();
      edited.textContent = recordingNotice(session.id);
      edited.hidden = !edited.textContent;
      if (live()) {
        const state = currentRecording().state;
        fill(notice, h("div", { class: "note split" }, h("p", { role: "status" }, t(state === "finishing" ? "session_finishing" : "session_live")),
          h("a", { class: "btn", href: "#spela-in" }, t("to_recording"))));
        return;
      }
      if (isBusy(session.job)) {
        progress.update(session.job);
        if (notice.firstChild !== progress.el) fill(notice, progress.el);
        return;
      }
      const failed = session.failed_steps.length > 0;
      const why = failed && session.job ? jobMessage(session.job) : "";
      const cancelled = session.job?.status === "cancelled";
      const fresh = !failed && !session.job && stepsFor(session).length > 0; // nobody has tried yet
      const missing = session.missing > 0 && plural("missing", session.missing);
      const message = retry || why;
      const waiting = unsaved();
      fill(notice, waiting, !waiting && (failed || message || missing || fresh) && h("div", { class: "note split" },
        h("div", null, missing && h("p", null, missing), failed && !cancelled && h("p", { class: "warn" }, failedText(session.failed_steps)),
          fresh && !message && h("p", null, t("not_processed")),
          h("p", { role: "status" }, message)),
        (failed || fresh) && h("button", { type: "button", id: "retry", class: "pri", onclick: again }, t(cancelled || fresh ? "process_again" : "retry"))));
    }

    /** Lines that are only in the server's memory, since the disk was full. */
    function unsaved() {
      if (!session.unsaved?.length) return null;
      const text = h("textarea", { id: "unsaved", readonly: true, rows: Math.min(10, session.unsaved.length + 1), lang: session.language });
      text.value = session.unsaved.map((line) => `${line.at === null ? "" : `[${clock(line.at)}] `}${line.text}`).join("\n");
      return h("div", { class: "note stack", id: "unsaved-note" }, h("p", { class: "warn", role: "alert" }, t("unsaved_warning")), h("label", null, t("unsaved_text"), text));
    }

    function drawTabs() {
      const now = shown();
      fill(tabs, TABS.map(([name, label]) => h("button", {
        type: "button", role: "tab", id: `tab-${name}`, "aria-controls": "panel", "aria-selected": String(name === now),
        tabindex: name === now ? "0" : "-1", onclick: () => ctx.go(sessionHash(session.id, name)),
      }, t(label))));
      panel.setAttribute("aria-labelledby", `tab-${now}`);
      // On a narrow screen the row of tabs scrolls: keep the chosen one in view.
      const chosen = tabs.querySelector("[aria-selected=true]");
      line.update(session, { tab: now, at });
      const right = chosen.offsetLeft + chosen.offsetWidth - tabs.offsetLeft;
      tabs.scrollLeft = Math.max(0, right - tabs.clientWidth);
    }

    tabs.addEventListener("keydown", (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      let next = step && (TABS.findIndex(([name]) => name === shown()) + step + TABS.length) % TABS.length;
      if (e.key === "Home") next = 0;
      if (e.key === "End") next = TABS.length - 1;
      if (next === undefined) return;
      e.preventDefault();
      ctx.go(sessionHash(session.id, TABS[next][0]));
      document.getElementById(`tab-${TABS[next][0]}`).focus();
    });

    function drawPanel() {
      const now = shown();
      if (tools.panel(now, panel)) return;
      fill(panel, tools.editButton(now), { sammanfattning: summary, putsad: polished, original, anteckningar: notes }[now]());
    }

    const html = (text) => serverHtml(text, { lang: session.language, timeLink });

    /** Link to the original line nearest a time, or nothing if there is no such line. */
    function timeLink(seconds, text) {
      if (nearest(seconds) === null) return null;
      return h("a", { href: sessionHash(session.id, "original", seconds), "aria-label": t("time_link", { time: text }) }, text);
    }

    function nearest(seconds) {
      let best = null;
      (session.original ?? []).forEach((line, i) => {
        if (line.at === null) return;
        const off = Math.abs(line.at - seconds);
        if (best === null || off < best.off) best = { i, off };
      });
      return best?.i ?? null;
    }

    function summary() {
      const s = session;
      const text = s.summary_html ? html(s.summary_html) : h("p", { class: "dim" }, t("no_summary"));
      if (!s.actions.length && !s.decisions.length && !actions.editing()) return text;
      return h("div", { class: "cols" }, text, h("div", { class: "stack big" },
        (s.actions.length > 0 || actions.editing()) && h("section", { class: "stack" }, h("h2", null, t("actions")), actions.el),
        s.decisions.length > 0 && h("section", { class: "stack" }, h("h2", null, t("decisions")), h("ul", { class: "plain" }, s.decisions.map((d) =>
          h("li", { "data-at": d.at }, h("span", { lang: s.language }, d.text), " ", when(d.at)))))));
    }

    function when(seconds) {
      return seconds !== null && seconds !== undefined && h("small", null, timeLink(seconds, clock(seconds)) ?? clock(seconds));
    }

    function polished() {
      if (!session.polished) return h("p", { class: "dim" }, t("not_polished"));
      return session.body_html ? html(session.body_html) : h("p", { class: "dim" }, t("empty_text_body"));
    }

    function original() {
      const help = h("p", { class: "dim" }, t("original_help"));
      if (session.original) {
        const target = at === null ? null : nearest(at);
        return session.original.length ? [help, h("div", { lang: session.language }, session.original.map((line, i) =>
          h("div", { class: i === target ? "tr on" : "tr", tabindex: i === target && "-1" }, h("span", { class: "ts" }, line.at === null ? "" : clock(line.at)),
            h("p", null, marked(line)))))] : h("p", { class: "dim" }, t("empty_text_body"));
      }
      return h("p", { class: "dim" }, t("no_original"));
    }

    function notes() {
      if (!session.notes.length) return h("p", { class: "dim" }, t("no_notes"));
      return session.notes.map((note) => h("div", { class: "tr", "data-at": note.at },
        h("span", { class: "ts" }, note.at === null ? "" : timeLink(note.at, clock(note.at)) ?? clock(note.at)), h("p", null, note.text)));
    }

    /** Go to the place that a time link, a station or a search hit points at. */
    function focusLine() {
      const target = (!place && shown() === "original" && panel.querySelector(".tr.on")) || findPlace(panel, at, place);
      const words = target && highlight(target, place?.match);
      place = null;
      if (!target) return false;
      panel.querySelectorAll(".on").forEach((el) => el.classList.remove("on"));
      target.classList.add("on");
      target.tabIndex = -1;
      target.focus({ preventScroll: true });
      const { top, height } = (words ?? target).getBoundingClientRect();
      scrollBy(0, top - Math.max(16, (innerHeight - height) / 2));
      return true;
    }

    function again({ currentTarget: button }) {
      if (following) return;
      button.setAttribute("aria-disabled", "true"); // not `disabled`, which loses the focus
      button.textContent = t("starting");
      run();
    }

    /** Run the steps it needs, or those of `choice` (see chooseSteps). */
    async function run(choice) {
      if (following) return;
      following = true;
      retry = "";
      const result = await retrySession(ctx, session, working, choice);
      if (!ctx.left) await finished(result);
    }

    /** Show how far a job has come, and what each step has given. */
    function working(job) {
      const count = ({ steps = [] } = {}) => steps.filter(({ status }) => status === "done").length;
      const more = session.job?.id === job.id && count(job) > count(session.job);
      const began = !isBusy(session.job);
      session.job = job;
      if (isBusy(job)) keepBox(began ? draw : drawNotice); // the text can't be edited while it runs
      if (more && isBusy(job)) reload();
    }

    /** Redraw the box, and keep the keyboard focus in it if it was there. */
    function keepBox(redraw) {
      const had = notice.contains(document.activeElement);
      redraw();
      if (had && !notice.contains(document.activeElement)) (notice.querySelector("button") ?? panel).focus({ preventScroll: true });
    }

    /** Say how the steps went and show what they changed. */
    async function finished(result) {
      following = false;
      refreshJobs(); // for the menu
      retry = ["refused", "unknown", "lost"].includes(result?.status) ? result.message : "";
      if (result?.status === "done") toast(result.message);
      session.job = null;
      gone = result?.id ?? gone;
      if (!result || result.status === "refused") keepBox(drawNotice);
      else await reload();
      follow(); // one that has begun since
    }

    async function reload() {
      let next;
      const mine = ++asked;
      const before = changes;
      try {
        next = await get(sessionPath(session.id), { signal: ctx.signal });
      } catch (error) {
        if (!ctx.left && error.status !== 0) toast(error.message);
        return;
      }
      if (mine !== asked) return;
      if (before !== changes) return reload(); // it may be from before the change
      if (next.job?.id === gone && isBusy(next.job)) next.job = null;
      const same = next.revision !== undefined && next.revision === session.revision;
      // A step may have gone further while this answer was on its way.
      if (following && session.job?.id === next.job?.id) next.job = session.job;
      session = next;
      keepBox(same ? drawNotice : draw);
    }

    /** A job started elsewhere, such as after the recording: wait for it and show the result. */
    async function follow() {
      if (following || !isBusy(session.job)) return;
      following = true;
      const { id } = session.job;
      let last;
      try {
        last = await followJob(ctx, session.job, working);
      } catch (error) {
        last = { status: "unknown", message: error.message };
      }
      if (ctx.left) return;
      await finished({ id, status: last.status, message: last.message ?? jobMessage(last) });
    }

    // The text grows while it is being recorded, and is complete when that has ended.
    let wasLive = live();
    const catchUp = () => reload().then(follow);
    ctx.listen(window, "mic2md:state", () => {
      if (live() !== wasLive) keepBox(draw); // what can be edited is another
      if (live() || wasLive) catchUp();
      else keepBox(drawNotice);
      wasLive = live();
    });
    ctx.listen(window, "mic2md:jobs", () => following || catchUp());
    ctx.interval(() => (live() || session.unsaved?.length) && !document.hidden && catchUp(), 3000);
    ctx.listen(window, "mic2md:actions", (e) => e.detail.id === session.id && e.detail.from !== actions.el && reload());
    ctx.listen(window, "mic2md:session", (e) => e.detail === session.id && reload());
    draw();
    follow();
    return {
      focus: () => (at !== null || place !== null) && focusLine(),
      update(next) {
        const from = at;
        const inPanel = panel.contains(document.activeElement);
        ({ tab, at } = next);
        place = take(session.id, tab);
        keepFocus(() => {
          drawTabs();
          drawPanel();
        });
        if (((at !== null || place) && focusLine()) || !inPanel) return;
        // Back from a line: to the time that led there.
        const href = from !== null && sessionHash(session.id, "original", from);
        const link = [...panel.querySelectorAll("a")].find((a) => a.getAttribute("href") === href);
        (link ?? panel).focus();
      },
    };
  },
};
