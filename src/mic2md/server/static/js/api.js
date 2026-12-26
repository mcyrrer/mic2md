// The only place that talks to the server.
import { known, t } from "./i18n.js";

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

/** Called when the server says the browser is not signed in; set by app.js. */
export const hooks = { unauthorized() {} };

async function request(method, path, { body, signal } = {}) {
  const headers = {};
  if (method !== "GET") headers["X-Mic2md"] = "1";
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, { method, headers, signal, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(0, "offline", t("error_offline"));
  }
  const data = await response.json().catch((error) => {
    if (error.name === "AbortError") throw error;
    return null;
  });
  if (response.ok) {
    if (data === null) throw new ApiError(response.status, "bad_answer", t("error_generic", { status: response.status }));
    return data;
  }
  const error = new ApiError(
    response.status,
    data?.error?.code ?? "unknown",
    known(`error_${data?.error?.code}`) ?? (data?.error?.message || t("error_generic", { status: response.status })),
  );
  if (response.status === 401) hooks.unauthorized();
  throw error;
}

export const get = (path, options) => request("GET", path, options);
export const post = (path, body = {}) => request("POST", path, { body });

export const patch = (path, body) => request("PATCH", path, { body });

/** Path for a session's calls. */
export const sessionPath = (id, rest = "") => `/api/sessions/${encodeURIComponent(id)}${rest}`;

export const isAbort = (error) => error?.name === "AbortError";
/** Why something failed, from `{code, message}`: in the user's language if the code is known. */
export const errorText = (error, vars) => known(`error_${error?.code}`, vars) ?? ((typeof error === "string" ? error : error?.message) || t("unknown_error"));
