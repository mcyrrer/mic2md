// Consent for the cloud, and running LLM steps on a saved session.
import { get, post, sessionPath } from "./api.js";
import { ask } from "./dialog.js";
import { fill, h } from "./dom.js";
import { problemText } from "./editor.js";
import { destination, number } from "./format.js";
import { t } from "./i18n.js";
import { currentStatus, llmText, refreshJobs, refreshStatus } from "./shell.js";

/**
 * Ask before a sensitive text is sent to a cloud service. Resolves to "yes", "no" or, if `plain`
 * is offered, "plain": go on without the LLM.
 */
export function askCloudConsent(status, { plain = false } = {}) {
  return new Promise((resolve) => {
    const button = (value, text, look) => h("button", { value, class: look }, text);
    const dialog = h("dialog", { "aria-labelledby": "consent-title" },
      h("form", { method: "dialog", class: "stack" },
        h("h2", { id: "consent-title" }, t("consent_title")),
        h("p", null, t("consent_text", { backend: destination({ ...status, cloud: true }) })),
        plain && h("p", null, t("consent_plain_help")),
        h("div", { class: "row" }, button("no", t("cancel"), "pri"),
          plain && button("plain", t("consent_plain")), button("yes", t("consent_yes")))));
    dialog.addEventListener("close", () => {
      dialog.remove();
      resolve(dialog.returnValue || "no");
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}

export const isBusy = (job) => ["waiting", "running"].includes(job?.status);

const MARK = { done: "✓", running: "●", failed: "✕" };

/** The steps of a job, and a button that cancels it. */
export function jobProgress() {
  let job = null;
  const title = h("p");
  const list = h("ul", { class: "steps" });
  const said = h("p", { class: "sr", role: "status" });
  const problem = h("p", { class: "warn", role: "alert" });
  const cancel = h("button", { type: "button", id: "cancel-job", onclick: async () => {
    if (cancel.getAttribute("aria-disabled")) return;
    cancel.setAttribute("aria-disabled", "true");
    cancel.textContent = t("cancelling");
    try {
      await post(`/api/jobs/${encodeURIComponent(job.id)}/cancel`);
    } catch (error) {
      if (error.status !== 404) problem.textContent = error.message;
      ready();
    }
  } });
  function ready() {
    cancel.removeAttribute("aria-disabled");
    cancel.textContent = t("cancel");
  }
  const row = ({ name, status, chars }) => h("li", { class: status }, h("span", { "aria-hidden": "true" }, MARK[status] ?? "○"),
    h("span", null, t(`step_${name}`), h("span", { class: "sr" }, `, ${t(`status_${status}`)}`),
      status === "running" && chars > 0 && h("small", null, ` ${t("chars", { n: number(chars) })}`),
      ["failed", "cancelled", "skipped"].includes(status) && h("small", { "aria-hidden": "true" }, ` ${t(`status_${status}`)}`)));
  return {
    el: h("div", { class: "note stack", id: "job" }, title, list, h("p", { class: "dim" }, t("raw_saved")), problem, h("div", null, cancel), said),
    update(next) {
      if (job?.id !== next.id) {
        ready();
        problem.textContent = "";
      }
      job = next;
      title.textContent = t(job.status === "waiting" ? "process_waiting" : "process_running");
      fill(list, job.steps.map(row));
      // Say when another step begins, not every batch of characters.
      const now = job.steps.find(({ status }) => status === "running");
      const text = now ? `${t(`step_${now.name}`)}, ${t("status_running")}` : "";
      if (text && said.textContent !== text) said.textContent = text;
    },
  };
}

/**
 * Follow a job until it stops; `onChange(job)` gets every answer. One the server no longer knows
 * (it was restarted) is "lost".
 */
export async function followJob(ctx, job, onChange = () => {}) {
  let misses = 0;
  while (isBusy(job)) {
    await ctx.sleep(700);
    try {
      job = await get(`/api/jobs/${encodeURIComponent(job.id)}`, { signal: ctx.signal });
      misses = 0;
      if (!ctx.left) onChange(job);
    } catch (error) {
      if (error.status === 404) return { status: "lost" };
      if (ctx.left || error.status || ++misses > 5) throw error;
    }
  }
  return job;
}

/** What to say about a job that has stopped. */
export const jobMessage = ({ status, error }) =>
  status === "failed" && error ? `${t("process_failed")} ${llmText(error)}` : t(`process_${status}`);

const ALL_STEPS = ["polish", "tags", "actions", "summary"];

/** The steps a session needs: those that failed, or all if nothing has been done with its text, as
 * after a crash or a recording without AI. */
export function stepsFor(session) {
  if (session.failed_steps.length || session.polished || isBusy(session.job)) return session.failed_steps;
  return (session.original?.length ?? 0) > session.missing ? ALL_STEPS : [];
}

const EDITED = { polish: "body_edited", summary: "summary_edited" };

/** Which steps to run on a session, and a line about where its text goes. Resolves to
 * {steps, status}, where `status` is what that line said, or null. */
export async function chooseSteps(session) {
  const needed = stepsFor(session);
  const checked = needed.length ? needed : ["actions", "summary"];
  const warnings = {};
  const boxes = ALL_STEPS.map((name) => h("input", { type: "checkbox", id: `step-${name}`, "aria-describedby": `step-${name}-help`,
    checked: checked.includes(name), onchange: update }));
  const problem = h("p", { class: "warn", role: "alert" });
  const where = h("p", { id: "step-where" });
  const rows = ALL_STEPS.map((name, i) => {
    warnings[name] = h("span", { class: "warn" }, t("step_edited"));
    return h("div", null, h("label", { class: "ck" }, boxes[i], t(`redo_${name}`)),
      h("small", { id: `step-${name}-help` }, t(`redo_${name}_help`), " ", session[EDITED[name]] && warnings[name]));
  });
  let status = null;
  function update() {
    for (const [i, name] of ALL_STEPS.entries()) warnings[name].hidden = !boxes[i].checked;
    problem.textContent = "";
  }
  function showWhere() {
    status = currentStatus();
    where.textContent = whereText(status);
    where.className = status && !status.cloud ? "" : "warn";
  }
  update();
  showWhere();
  addEventListener("mic2md:status", showWhere);
  const chosen = () => ALL_STEPS.filter((name, i) => boxes[i].checked);
  const answer = ask(t("redo_title"), [h("div", { class: "stack tight" }, rows), where, problem], [["yes", t("process_again"), "pri"], ["", t("cancel")]]);
  boxes[0].form.addEventListener("submit", (e) => {
    if (e.submitter?.value !== "yes" || chosen().length) return;
    e.preventDefault();
    problem.textContent = t("redo_none");
  });
  const yes = (await answer) === "yes";
  removeEventListener("mic2md:status", showWhere);
  return yes ? { steps: chosen(), status } : null;
}

/** Where the text goes when it is processed. `cloud` is the key of the sentence about a cloud. */
export const whereText = (status, cloud = "where_cloud") => (!status ? t("mode_unknown")
  : [t(status.cloud ? cloud : "before_local", { backend: destination(status) }), status.backend === "copilot" && t("copilot_text")].filter(Boolean).join(" "));

/** What the user was told, for the server to compare with what is true when the call arrives. */
export const asShown = ({ cloud, backend, model, llm_url }) => ({ cloud_shown: cloud, llm_shown: { backend, model, llm_url } });

/** Start steps: those it needs, or `choice`. Resolves to a Job, a message (string), or null for "no". */
export async function startSteps(session, choice = null) {
  let status = choice ? choice.status : currentStatus();
  if (!status) {
    status = await refreshStatus();
    if (!status) return t("status_unknown");
    if (status.cloud) return t("status_check"); // the user has only just been told
  }
  const body = { steps: choice?.steps ?? stepsFor(session), allow_cloud: false, ...asShown(status) };
  try {
    for (;;) {
      try {
        return await post(sessionPath(session.id, "/process"), body);
      } catch (error) {
        if (error.code === "cloud_consent_required" && !body.allow_cloud) {
          if ((await askCloudConsent(status)) !== "yes") return null;
          body.allow_cloud = true;
        } else if (error.code === "edited" && !body.replace_edited) {
          const { keep_raw: kept } = await get("/api/settings").catch(() => ({}));
          const yes = await ask(t("replace_title"), [t("replace_text"), kept && t("replace_kept")].filter(Boolean), [["", t("cancel"), "pri"], ["yes", t("replace_yes")]]);
          if (yes !== "yes") return null;
          body.replace_edited = true;
        } else throw error;
      }
    }
  } catch (error) {
    if (error.code === "cloud_changed") await refreshStatus();
    return [404, 405, 501].includes(error.status) && error.code !== "not_found" ? t("process_unavailable") : problemText(error, { conflict: "process_conflict" });
  }
}

/** Run the failed steps again, or those of `choice`, and wait. Resolves to {id, status, message}, or null if nothing ran. */
export async function retrySession(ctx, session, onChange = () => {}, choice = null) {
  const job = await startSteps(session, choice);
  if (!job || ctx.left) return null;
  if (typeof job === "string") return { status: "refused", message: job };
  refreshJobs(); // for the menu
  onChange(job);
  try {
    const last = await followJob(ctx, job, onChange);
    return { id: job.id, status: last.status, message: jobMessage(last) };
  } catch (error) {
    return ctx.left ? null : { status: "unknown", message: error.message };
  }
}
