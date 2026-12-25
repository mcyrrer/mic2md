// Consent for the cloud, and running LLM steps on a saved session.
import { get, post, sessionPath } from "./api.js";
import { h } from "./dom.js";
import { destination } from "./format.js";
import { t } from "./i18n.js";
import { currentStatus, refreshStatus } from "./shell.js";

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

/** Follow a job until it stops. One the server no longer knows (it was restarted) is "lost". */
export async function followJob(ctx, job) {
  let misses = 0;
  while (job.status === "running") {
    await ctx.sleep(1000);
    try {
      job = await get(`/api/jobs/${encodeURIComponent(job.id)}`, { signal: ctx.signal });
      misses = 0;
    } catch (error) {
      if (error.status === 404) return { status: "lost" };
      if (ctx.left || error.status || ++misses > 5) throw error;
    }
  }
  return job;
}

/** What to say about a job that has stopped. */
export const jobMessage = ({ status, error }) =>
  status === "failed" && error ? `${t("process_failed")} ${error}` : t(`process_${status}`);

/** Start the failed steps again. Resolves to a Job, a message (string), or null for "no". */
async function startSteps(session) {
  const status = currentStatus() ?? (await refreshStatus());
  if (!status) return t("status_unknown");
  const send = (allow_cloud) => post(sessionPath(session.id, "/process"),
    { steps: session.failed_steps, allow_cloud, cloud_shown: status.cloud });
  try {
    return await send(false).catch(async (error) => {
      if (error.code !== "cloud_consent_required") throw error;
      return (await askCloudConsent(status)) === "yes" ? send(true) : null;
    });
  } catch (error) {
    if (error.code === "cloud_changed") await refreshStatus();
    return [404, 405, 501].includes(error.status) ? t("process_unavailable") : error.message;
  }
}

/** Run the failed steps again and wait. Resolves to {id, status, message}, or null if nothing ran. */
export async function retrySession(ctx, session) {
  const job = await startSteps(session);
  if (!job || ctx.left) return null;
  if (typeof job === "string") return { status: "refused", message: job };
  try {
    const last = await followJob(ctx, job);
    return { id: job.id, status: last.status, message: jobMessage(last) };
  } catch (error) {
    return ctx.left ? null : { status: "unknown", message: error.message };
  }
}
