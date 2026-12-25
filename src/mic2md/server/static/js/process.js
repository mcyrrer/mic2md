// Consent for the cloud, and running LLM steps on a saved session.
import { get, post, sessionPath } from "./api.js";
import { h } from "./dom.js";
import { backendName } from "./format.js";
import { t } from "./i18n.js";

/** Ask before a sensitive text is sent to a cloud service. Resolves to true or false. */
export function askCloudConsent(status) {
  return new Promise((resolve) => {
    const dialog = h("dialog", { "aria-labelledby": "consent-title" },
      h("form", { method: "dialog", class: "stack" },
        h("h2", { id: "consent-title" }, t("consent_title")),
        h("p", null, t("consent_text", { backend: backendName(status) })),
        h("div", { class: "row" },
          h("button", { value: "no", class: "pri" }, t("cancel")),
          h("button", { value: "yes" }, t("consent_yes")))));
    dialog.addEventListener("close", () => {
      dialog.remove();
      resolve(dialog.returnValue === "yes");
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}

/**
 * Run `send(allowCloud)`. If the server wants consent for a sensitive text, ask and send again.
 * Resolves to null when the user says no.
 */
export async function withConsent(send) {
  try {
    return await send(false);
  } catch (error) {
    if (error.code !== "cloud_consent_required") throw error;
    const status = await get("/api/status").catch(() => null);
    return (await askCloudConsent(status)) ? send(true) : null;
  }
}

/** The steps to run again. After a failed polish the summary was never tried, so it is included. */
export function stepsToRetry(session) {
  const wanted = new Set(session.failed_steps);
  if (wanted.has("polish") && !session.has_summary) wanted.add("tags").add("summary");
  return ["polish", "tags", "actions", "summary"].filter((step) => wanted.has(step));
}

/** Follow a job until it stops. */
export async function followJob(ctx, job) {
  let misses = 0;
  while (job.status === "running") {
    await ctx.sleep(1000);
    try {
      job = await get(`/api/jobs/${encodeURIComponent(job.id)}`, { signal: ctx.signal });
      misses = 0;
    } catch (error) {
      if (ctx.left || error.status || ++misses > 5) throw error;
    }
  }
  return job;
}

/**
 * Run the failed steps again and wait. Resolves to {ok, message, tone}, or null if the user said no
 * to the cloud.
 */
export async function retrySession(ctx, session) {
  try {
    const steps = stepsToRetry(session);
    const job = await withConsent((allow_cloud) => post(sessionPath(session.id, "/process"), { steps, allow_cloud }));
    if (!job || ctx.left) return null;
    const { status } = await followJob(ctx, job);
    return status === "done" ? { ok: true, message: t("process_done") } : { ok: false, message: t("process_failed") };
  } catch (error) {
    if ([404, 405, 501].includes(error.status)) return { ok: false, message: t("process_unavailable") };
    if (error.name === "AbortError") return null;
    return { ok: false, message: error.message };
  }
}
