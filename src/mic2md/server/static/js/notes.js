// The note being written and the notes that could not be saved. Nothing the user typed goes away
// before the server has it or the user says so.
import { post, sessionPath } from "./api.js";
import { fill, h } from "./dom.js";
import { problemText } from "./editor.js";
import { t } from "./i18n.js";

let draft = "";
let field = null; // {show(text), problem(message)}: the note field, while it is on screen
let recording = null; // {id, live, elapsed, since}: the recording the draft belongs to
let stopping = false;
let pending = 0; // notes on their way
let saving = Promise.resolve();
let kept = []; // {id: session id or null, at, text, message, number, busy}
let numbers = 0;

/** Seconds into the recording now; `since` is null when the clock stands still. */
function elapsedNow() {
  const { elapsed = null, since = null } = recording ?? {};
  return since === null ? elapsed : elapsed + Math.floor((performance.now() - since) / 1000);
}

export const getDraft = () => draft;

export function setDraft(text) {
  draft = text;
  field?.show(text);
}

/** Connect the note field; returns a function that disconnects it. */
export function useField(next) {
  field = next;
  return () => {
    if (field === next) field = null;
  };
}

/** Take the text out of the field and send it. Notes go one at a time, in order. */
export function send() {
  const text = draft.trim();
  if (!text) return saving;
  setDraft("");
  field?.problem("");
  const { id = null } = recording ?? {};
  const elapsed = elapsedNow();
  pending++;
  saving = saving.then(async () => {
    try {
      await post("/api/recordings/current/notes", { text, session_id: id }); // shown when it comes back as an event
    } catch (error) {
      const message = `${t("note_failed")} ${error.message}`;
      if (recording?.live && recording.id === id && !stopping && !draft) {
        setDraft(text);
        field?.problem(message);
      } else keep({ id, at: elapsed, text, message });
    } finally {
      pending--;
    }
  });
  return saving;
}

/** Send everything, then run `stop`. What can't be sent is kept in the box. */
export async function sendAll(stop) {
  stopping = true;
  try {
    await send();
    await send(); // typed while waiting
    return await stop();
  } finally {
    stopping = false;
  }
}

/** Told about every known state. A draft whose recording is over goes to the box. */
export function follow(rec, live) {
  // The id comes when the microphone opens; until then the recording has none.
  const same = recording?.id === rec.session_id || (live && recording?.live && recording.id === null);
  const at = Math.floor(rec.elapsed ?? 0);
  if (recording?.live && draft.trim() && (!live || !same)) {
    keep({ id: recording.id, at: same ? at : elapsedNow(), text: draft.trim(), message: "" });
    setDraft("");
  }
  recording = { id: rec.session_id, live, elapsed: at, since: rec.state === "recording" ? performance.now() : null };
}

/** The browser was signed out, so the note field is gone: put the draft in the box. */
export function signedOut() {
  const { id = null } = recording ?? {};
  const elapsed = elapsedNow();
  recording = null; // unknown until the next answer
  if (draft.trim()) keep({ id, at: elapsed, text: draft.trim(), message: "" });
  setDraft("");
}

function keep(note) {
  kept.push({ ...note, number: numbers++ });
  draw();
}

/** Send a kept note, after the others that are on their way so that they stay in order. */
function add(note) {
  if (note.busy) return;
  note.busy = true;
  draw();
  saving = saving.then(async () => {
    try {
      if (recording?.live && recording.id === note.id) await post("/api/recordings/current/notes", { text: note.text, session_id: note.id });
      else await post(sessionPath(note.id, "/notes"), { text: note.text, at: note.at });
      drop(note);
      dispatchEvent(new CustomEvent("mic2md:session", { detail: note.id }));
    } catch (error) {
      note.message = problemText(error, { not_found: "note_add_unavailable" });
      note.busy = false;
      draw();
    }
  });
}

function drop(note) {
  const had = document.getElementById("kept").contains(document.activeElement);
  kept = kept.filter((other) => other !== note);
  draw();
  if (had && !document.getElementById("kept").contains(document.activeElement)) (document.querySelector("#kept button") ?? document.querySelector("#view h1"))?.focus();
}

/** The box above the page. It stays on every page until its notes are taken care of. */
export function draw() {
  const box = document.getElementById("kept");
  const focus = box.contains(document.activeElement) ? document.activeElement.id : "";
  box.hidden = !kept.length;
  fill(box, kept.length > 0 && [h("h2", { id: "kept-title" }, t("kept_title")), kept.map(row)]);
  if (focus) document.getElementById(focus)?.focus();
}

/** The ids have the note's own number: a click on its button can't land on another note. */
function row(note) {
  const i = note.number;
  const said = h("p", { role: "status" }, note.message);
  const text = h("textarea", { id: `kept-text-${i}`, readonly: true, "aria-labelledby": "kept-title",
    rows: Math.min(5, 1 + Math.floor(note.text.length / 60)) });
  text.value = note.text;
  const button = (name, onclick) => h("button", { type: "button", id: `kept-${name}-${i}`, onclick }, t(`kept_${name}`));
  const adding = note.id && button("add", () => add(note));
  if (note.busy) {
    adding.setAttribute("aria-disabled", "true"); // not `disabled`, which loses the focus
    adding.textContent = t("saving");
  }
  return h("div", { class: "stack tight" }, text, said, h("div", { class: "row" },
    adding,
    button("copy", async () => {
      try {
        await navigator.clipboard.writeText(note.text);
        said.textContent = t("kept_copied");
      } catch {
        text.focus();
        text.select();
        said.textContent = t("kept_select");
      }
    }),
    !note.busy && button("discard", () => drop(note))));
}

addEventListener("mic2md:moved", ({ detail: { from, to } }) => {
  for (const note of kept) if (note.id === from) note.id = to;
});

addEventListener("beforeunload", (e) => {
  if (pending || kept.length || draft.trim()) e.preventDefault();
});
