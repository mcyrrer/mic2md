import { get, sessionPath } from "../api.js";
import { fill, h, icon, keepFocus, serverHtml } from "../dom.js";
import { clock, day, duration, failedText, marked, time } from "../format.js";
import { t } from "../i18n.js";
import { followJob, jobMessage, retrySession } from "../process.js";
import { overviewHash, sessionHash } from "../router.js";
import { toast } from "../shell.js";

const TABS = [
  ["sammanfattning", "tab_summary"], ["putsad", "tab_polished"], ["original", "tab_original"], ["anteckningar", "tab_notes"],
];

export default {
  key: ({ id }) => id,

  async mount(ctx, params) {
    document.title = "mic2md";
    fill(ctx.el, h("p", { class: "dim", role: "status" }, t("loading")));
    let session = await get(sessionPath(params.id), { signal: ctx.signal });
    let { tab, at } = params;
    let retry = null; // {busy, message}
    let gone = null; // id of a job that has stopped, whatever the session says

    const head = h("div");
    const notice = h("div");
    const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": t("session_tabs") });
    const panel = h("div", { class: "panel", role: "tabpanel", id: "panel", tabindex: "0" });
    fill(ctx.el, head, notice, tabs, panel);

    const shown = () => tab ?? (session.has_summary ? "sammanfattning" : session.polished ? "putsad" : "original");

    function draw() {
      const s = session;
      const title = s.title || t(s.sensitive ? "private_title" : "untitled");
      // The browser's tab and history count as lists: no sensitive title there.
      document.title = `${s.sensitive ? t("private_title") : title} – mic2md`;
      const about = [`${day(s.started)} ${time(s.started)}`, s.duration !== null && duration(s.duration),
        s.type === "thoughts" && t("type_thoughts").toLowerCase()].filter(Boolean).join(", ");
      keepFocus(() => {
        fill(head, h("div", { class: "head" }, h("div", { class: "stack tight" }, h("h1", { id: "title" }, title),
          h("p", { class: "dim" }, about, s.participants.length > 0 && `. ${s.participants.join(", ")}`),
          (s.tags.length > 0 || s.sensitive) && h("div", { class: "row" },
            // A link would put a sensitive session's tag in the address and the history.
            s.tags.map((tag) => (s.sensitive ? h("span", { class: "tag" }, tag) : h("a", { class: "tag", href: overviewHash({ tag }) }, tag))),
            s.sensitive && h("span", { class: "tag" }, icon("lock"), t("sensitive_mark"))))));
        drawNotice();
        drawTabs();
        drawPanel();
      });
    }

    function drawNotice() {
      const busy = retry?.busy || session.job?.status === "running";
      const failed = session.failed_steps.length > 0;
      const why = session.job?.status === "failed" ? jobMessage(session.job) : "";
      fill(notice, (failed || busy || retry?.message || why) && h("div", { class: "note split" },
        h("div", null, failed && h("p", { class: "warn" }, failedText(session.failed_steps)),
          h("p", { role: "status" }, busy ? t("process_running") : retry?.message || why)),
        failed && !busy && h("button", { type: "button", id: "retry", class: "pri", onclick: again }, t("retry"))));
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
      fill(panel, { sammanfattning: summary, putsad: polished, original, anteckningar: notes }[shown()]());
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
      if (!s.actions.length && !s.decisions.length) return text;
      return h("div", { class: "cols" }, text, h("div", { class: "stack big" },
        s.actions.length > 0 && h("section", { class: "stack" }, h("h2", null, t("actions")), h("ul", { class: "plain acts" }, s.actions.map(action))),
        s.decisions.length > 0 && h("section", { class: "stack" }, h("h2", null, t("decisions")), h("ul", { class: "plain" }, s.decisions.map((d) =>
          h("li", null, d.text, " ", when(d.at)))))));
    }

    function action(a) {
      const owner = !a.owner ? t("no_owner") : a.owner_confirmed ? a.owner : t("owner_unconfirmed", { owner: a.owner });
      return h("li", { class: a.done && "done" }, h("span", { "aria-hidden": "true" }, a.done ? "✓" : "○"),
        h("div", null, h("span", { class: "sr" }, t(a.done ? "action_done" : "action_open"), " "), h("strong", null, a.text),
          h("small", null, owner, a.due && `, ${t("due", { due: a.due })}`, " ", when(a.at))));
    }

    const when = (seconds) => seconds !== null && seconds !== undefined
      && h("small", null, timeLink(seconds, clock(seconds)) ?? clock(seconds));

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
      return session.notes.map((note) => h("div", { class: "tr" },
        h("span", { class: "ts" }, note.at === null ? "" : timeLink(note.at, clock(note.at)) ?? clock(note.at)), h("p", null, note.text)));
    }

    /** Go to the line a time link points at. */
    function focusLine() {
      const line = shown() === "original" && at !== null && panel.querySelector(".tr.on");
      if (!line) return false;
      line.focus({ preventScroll: true });
      line.scrollIntoView({ block: "center" });
      return true;
    }

    async function again() {
      retry = { busy: true };
      const had = document.activeElement?.id === "retry";
      drawNotice();
      const result = await retrySession(ctx, session);
      if (ctx.left) return;
      await finished(result);
      if (had && document.activeElement === document.body) (document.getElementById("retry") ?? panel).focus({ preventScroll: true });
    }

    /** Say how the steps went and show what they changed. */
    async function finished(result) {
      retry = { busy: false, message: result?.status === "done" ? "" : (result?.message ?? "") };
      if (result?.status === "done") toast(result.message);
      session.job = null;
      gone = result?.id ?? gone;
      if (!result || result.status === "refused") drawNotice();
      else await reload();
    }

    async function reload() {
      try {
        session = await get(sessionPath(session.id), { signal: ctx.signal });
        if (session.job?.id === gone) session.job = null;
        draw();
      } catch (error) {
        if (!ctx.left) toast(error.message);
      }
    }

    /** A job started elsewhere: wait for it and show the result. */
    async function follow() {
      if (session.job?.status !== "running") return;
      const { id } = session.job;
      let last;
      try {
        last = await followJob(ctx, session.job);
      } catch (error) {
        last = { status: "unknown", message: error.message };
      }
      if (ctx.left) return;
      await finished({ id, status: last.status, message: last.message ?? jobMessage(last) });
    }

    ctx.listen(window, "mic2md:session", (e) => e.detail === session.id && reload());
    draw();
    follow();
    return {
      focus: focusLine,
      update(next) {
        const from = at;
        const inPanel = panel.contains(document.activeElement);
        ({ tab, at } = next);
        keepFocus(() => {
          drawTabs();
          drawPanel();
        });
        if (focusLine() || !inPanel) return;
        // Back from a line: to the time that led there.
        const href = from !== null && sessionHash(session.id, "original", from);
        const link = [...panel.querySelectorAll("a")].find((a) => a.getAttribute("href") === href);
        (link ?? panel).focus();
      },
    };
  },
};
