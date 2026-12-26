// Actions that can be ticked, edited and confirmed: the list of one session, and lists for several.
// Every change goes to the server with the revision it was made from, one at a time per session. If
// the file has changed, the change is only made again if that very action is as it was.
import { errorText, get, patch, sessionPath } from "./api.js";
import { fill, h, icon, keepFocus } from "./dom.js";
import { draftsOf, dropDraft, keepDraft, mayDrop } from "./drafts.js";
import { clock, day, listTitle, time, typeName } from "./format.js";
import { plural, t } from "./i18n.js";
import { sessionHash } from "./router.js";
import { toast } from "./shell.js";

const FIELDS = ["text", "done", "owner", "owner_confirmed", "due", "at"];
const same = (a, b) => FIELDS.every((name) => a[name] === b[name]);
let numbers = 0; // of rows, for their ids
const tidy = (value) => value.trim().replace(/\s+/g, " ");
const isDate = (text) => /^\d{4}-\d\d-\d\d$/.test(text);
/** Whether the day has passed, where the user is. (Swedish dates are written like that.) */
const overdue = ({ due, done }) => !done && isDate(due) && due < new Date().toLocaleDateString("sv-SE");

const originalLink = (id) => (at) => h("a", { href: sessionHash(id, "original", at), "aria-label": t("time_link", { time: clock(at) }) }, clock(at));

/**
 * The actions of session `id`. `wanted(action)`: which to show of those that turn up when a
 * change has met another one.
 * `changed({revision, action})` is called after each change, `stale()` when the file turned out to
 * be another. `compact` leaves out editing. `update(actions, revision)` takes in what the server
 * says now; what is being typed stays. It is a draft (see drafts.js) named action:<id>:<number>, so
 * it also stays when the page is made anew. `session` is what a list of several needs to show it then.
 */
export function actionList(ctx, { id, session = null, language, people = [], compact = false, wanted = () => true, timeLink = originalLink(id), changed, stale }) {
  const problem = h("div", { role: "alert" });
  const list = h("ul", { class: "plain acts" });
  const el = h("div", { "data-session": id }, problem, list);
  let rows = []; // {action, tick, message, form, gone}
  let orphans = []; // rows being edited whose action has changed
  let revision = "";
  let queue = Promise.resolve();
  let restored = compact;

  /** Open the forms that were there before the page was made anew. */
  function restore() {
    restored = true;
    for (const [draftKey, draft] of draftsOf(`action:${id}:`)) {
      const alike = rows.filter((row) => !row.form && same(row.action, draft.action));
      let row = alike.find((r) => r.action.n === draft.action.n) ?? alike[0];
      if (!row) {
        row = { key: `act-${id}-${numbers++}`, action: draft.action, gone: true, message: t("action_gone_edit") };
        orphans.push(row);
      }
      row.form = form(row, draftKey, draft);
    }
  }

  function update(actions, next, keep = () => true) {
    revision = next;
    const left = [...rows];
    const take = (action) => {
      const alike = left.filter((row) => same(row.action, action));
      const row = alike.find((r) => r.action.n === action.n) ?? alike[0];
      if (row) left.splice(left.indexOf(row), 1);
      return row;
    };
    const old = new Map(actions.map((action) => [action, take(action)]));
    rows = actions.filter((action) => old.get(action) || keep(action))
      .map((action) => Object.assign(old.get(action) ?? { key: `act-${id}-${numbers++}` }, { action }));
    for (const row of left) {
      row.gone = true;
      if (row.form) {
        row.message = t("action_gone_edit");
        orphans.push(row);
      }
    }
    if (!restored) restore();
    draw();
  }

  /** Change an action on the server. Resolves to whether it was done; tells the user if not. */
  function send(row, change) {
    const mine = queue.then(() => attempt(row, change));
    queue = mine.catch(() => {});
    return mine.then((action) => {
      row.message = "";
      return action;
    }, (error) => {
      if (!row.gone) row.message = errorText(error);
      else if (!row.form) fill(problem, h("p", { class: "warn" }, t("action_gone")));
      return null;
    }).then((action) => {
      row.tick = undefined;
      return action;
    });
  }

  async function attempt(row, change, again = true) {
    if (row.gone) throw new Error("gone");
    try {
      const answer = await patch(sessionPath(id, `/actions/${row.action.n}`), { revision, ...change });
      revision = answer.revision;
      row.action = answer.action;
      changed?.(answer);
      dispatchEvent(new CustomEvent("mic2md:actions", { detail: { id, from: el } }));
      return answer.action;
    } catch (error) {
      if (error.code !== "conflict" || !again) throw error;
      const session = await get(sessionPath(id));
      const moved = session.revision !== revision;
      update(session.actions, session.revision, wanted);
      stale?.();
      if (!moved) throw error; // something else is writing to the file
      return attempt(row, change, false);
    }
  }

  /** Make a change, say so and offer to undo it. */
  async function make(row, change, message, focus) {
    fill(problem);
    const before = { ...row.action };
    const action = await send(row, change);
    keepFocus(draw);
    if (!action) return false;
    const back = {};
    for (const name of ["text", "done", "due"]) if (action[name] !== before[name]) back[name] = before[name];
    if (action.owner !== before.owner) back.owner = before.owner;
    if (back.owner !== undefined || action.owner_confirmed !== before.owner_confirmed) back.owner_confirmed = before.owner_confirmed;
    // A deadline in words can't be put back.
    const undo = back.due && !isDate(back.due) ? null : async () => {
      const done = await send(row, back);
      draw();
      toast(done ? t("undone") : row.message || t("action_gone"));
      document.getElementById(focus)?.focus();
    };
    toast(t(message), { undo });
    return true;
  }

  function draw() {
    const shown = rows.map((row) => (row.form ? editing(row) : reading(row)));
    fill(list, orphans.map(editing), shown);
  }

  function about({ action }) {
    const { owner, owner_confirmed: sure, due, at } = action;
    return h("small", null, !owner ? t("no_owner") : sure ? owner : t("owner_unconfirmed", { owner }), due && `, ${t("due", { due })}`,
      overdue(action) && [", ", h("span", { class: "warn" }, t("overdue"))], " ", at !== null && at !== undefined && timeLink(at));
  }

  function reading(row) {
    const { action, key } = row;
    const { text, owner } = action;
    const box = h("input", { type: "checkbox", id: `${key}-done`, checked: row.tick ?? action.done, onchange: async () => {
      row.tick = box.checked;
      const change = box.checked;
      await make(row, { done: change }, change ? "action_is_done" : "action_is_open", box.id);
      if (row.gone) (list.querySelector("input") ?? ctx.el.querySelector("h1"))?.focus({ preventScroll: true });
    } });
    const confirm = `${key}-confirm`;
    const edit = `${key}-edit`;
    return h("li", { class: action.done && "done", "data-at": action.at, "data-n": action.n },
      h("label", { class: "tick" }, box, h("span", { class: "sr" }, t("action_tick", { text }))),
      h("div", null, h("strong", { lang: language }, text), about(row),
        row.message && h("p", { class: "warn", role: "alert" }, row.message),
        h("div", { class: "row" },
          owner && !action.owner_confirmed && !action.done && h("button", { type: "button", class: "small", id: confirm, "aria-label": t("action_confirm_what", { owner, text }), onclick: async () => {
            await make(row, { owner_confirmed: true }, "action_is_confirmed", confirm);
            if (!document.getElementById(confirm)) document.getElementById(box.id)?.focus({ preventScroll: true });
          } }, t("action_confirm")),
          !compact && h("button", { type: "button", class: "small txt", id: edit, "aria-label": t("action_edit_what", { text }), onclick: () => {
            row.form = form(row, `action:${id}:${numbers++}`);
            row.message = "";
            draw();
            row.form.querySelector("textarea").focus();
          } }, t("action_edit")))));
  }

  /** The form is made once, so that what is typed survives everything that is drawn again. */
  function editing(row) {
    row.form.alert(row.message ?? "", row.gone);
    return h("li", { class: "editing" }, row.form);
  }

  function form(row, draftKey, draft = null) {
    const { key } = row;
    // Compared with what the form was opened with: another change here may have come in between.
    const action = draft?.action ?? { ...row.action };
    const words = action.due && !isDate(action.due);
    draft ??= { action, session, text: action.text, owner: action.owner, due: words ? "" : action.due, sure: action.owner_confirmed };
    const changes = () => {
      const change = {};
      if (tidy(draft.text) !== action.text) change.text = tidy(draft.text);
      if (tidy(draft.owner) !== action.owner) change.owner = tidy(draft.owner);
      else if (draft.owner && draft.sure !== action.owner_confirmed) change.owner_confirmed = draft.sure;
      if (draft.due ? draft.due !== action.due : action.due && !words) change.due = draft.due;
      return change;
    };
    draft.dirty = () => Object.keys(changes()).length > 0;
    draft.words = () => [draft.text, draft.owner && `${t("action_owner")}: ${draft.owner}`, draft.due && `${t("action_due")}: ${draft.due}`].filter(Boolean).join("\n");
    keepDraft(draftKey, draft);
    const typed = (name) => (e) => { draft[name] = e.currentTarget.value; };
    const text = h("textarea", { id: `${key}-text`, rows: 2, maxlength: 500, lang: language, value: draft.text, oninput: typed("text") });
    const owner = h("input", { id: `${key}-owner`, maxlength: 100, autocomplete: "off", list: `${key}-people`, value: draft.owner, oninput: typed("owner") });
    const due = h("input", { id: `${key}-due`, type: "date", value: draft.due, "aria-describedby": words && `${key}-words`, oninput: typed("due") });
    const sure = h("input", { id: `${key}-sure`, type: "checkbox", checked: draft.sure, onchange: () => { draft.sure = sure.checked; } });
    const message = h("p", { class: "warn", role: "alert" });
    const save = h("button", { type: "submit", class: "pri", id: `${key}-save` }, t("action_save"));
    const close = () => {
      dropDraft(draftKey);
      row.form = null;
      orphans = orphans.filter((other) => other !== row);
      row.message = "";
      draw();
      (document.getElementById(`${key}-edit`) ?? list.querySelector("input") ?? ctx.el.querySelector("h1"))?.focus({ preventScroll: true });
    };
    const giveUp = async () => {
      if (!save.getAttribute("aria-disabled") && await mayDrop([draftKey])) close();
    };
    const el = h("form", { class: "stack tight", novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      if (row.gone || save.getAttribute("aria-disabled")) return;
      const change = changes();
      const wrong = change.text === "" ? [text, "action_empty"] : due.validity.badInput && [due, "action_bad_date"];
      if (wrong) {
        row.message = t(wrong[1]);
        el.alert(row.message);
        return wrong[0].focus();
      }
      if (!Object.keys(change).length) return close();
      save.setAttribute("aria-disabled", "true");
      save.textContent = t("action_saving");
      const done = await make(row, change, "action_is_saved", `${key}-edit`);
      save.removeAttribute("aria-disabled");
      save.textContent = t("action_save");
      // Typed on in a new form, after the page was made anew: that is kept.
      if (done && JSON.stringify(changes()) === JSON.stringify(change)) close();
    }, onkeydown: (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        giveUp();
      } else if (e.key === "Enter" && e.target === text && !e.isComposing) {
        e.preventDefault();
        el.requestSubmit(save);
      }
    } },
    h("label", null, t("action_text"), text),
    h("div", { class: "form" }, h("label", null, t("action_owner"), owner), h("label", null, t("action_due"), due)),
    words && h("p", { class: "dim", id: `${key}-words` }, t("action_due_words", { due: action.due })),
    action.owner && !action.owner_confirmed && h("label", { class: "ck" }, sure, t("action_confirm")),
    h("datalist", { id: `${key}-people` }, people.map((value) => h("option", { value }))), message,
    h("div", { class: "row" }, save, h("button", { type: "button", id: `${key}-cancel`, onclick: giveUp }, t("cancel"))));
    el.alert = (what, gone) => {
      if (message.textContent !== what) message.textContent = what;
      save.hidden = !!gone;
    };
    return el;
  }

  return {
    el,
    update: (actions, next) => keepFocus(() => update(actions, next)),
    /** Whether something is being typed. */
    editing: () => orphans.length > 0 || rows.some((row) => row.form),
  };
}

/** Entries of `/api/actions` or `/api/decisions` as [{session, revision, entries}]. */
export function bySession(items, name) {
  const groups = new Map();
  for (const item of items) {
    const key = `${item.session.id} ${item.session.started} ${item.session.duplicate ? groups.size : ""}`;
    if (!groups.has(key)) groups.set(key, { key, session: item.session, revision: item.revision, entries: [] });
    groups.get(key).entries.push(item[name]);
  }
  return [...groups.values()];
}

/** The heading of a session's group, and what can be said of one whose text is hidden. */
export function groupHead({ session }, heading = "h2") {
  const title = listTitle(session);
  return h("div", { class: "group" }, h(heading, null, session.sensitive && icon("lock"),
    session.duplicate ? title : h("a", { href: sessionHash(session.id, "sammanfattning"), id: `group-${session.id}` }, title)),
  h("small", null, `${day(session.started)} ${time(session.started)}, ${typeName(session.type).toLowerCase()}`),
  session.duplicate && h("p", { class: "warn" }, t("duplicate", { id: session.id })));
}

/** Actions of several sessions. `show(items)` takes the items of `/api/actions`. */
export function actionGroups(ctx, { heading, compact, wanted, changed }) {
  const el = h("div", { class: "stack big" });
  const lists = new Map(); // session id -> list
  /** Of what is being typed; also when the action is no longer one of these. */
  const edited = () => (compact ? [] : draftsOf("action:").map(([, draft]) => draft.session).filter(Boolean));
  return {
    el,
    editing: () => edited().length > 0,
    show(items) {
      const groups = bySession(items, "action");
      for (const session of edited()) if (!groups.some((group) => group.session.id === session.id)) groups.push({ session, revision: "", entries: [] });
      keepFocus(() => fill(el, groups.map((group) => {
        const { session, entries, revision } = group;
        const head = groupHead(group, heading);
        if (session.sensitive && entries.length) return h("section", null, head, h("p", { class: "hidden-text" }, plural("hidden_actions", entries.length)));
        if (session.duplicate) return h("section", null, head, h("ul", { class: "plain" }, entries.map((a) => h("li", null, a.text))));
        const list = lists.get(session.id)
          ?? actionList(ctx, { id: session.id, session, language: session.language, people: session.participants, compact, wanted, changed });
        lists.set(session.id, list);
        list.update(entries, revision);
        return h("section", null, head, list.el);
      })));
    },
  };
}
