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

let rotations = 0; // how many times the key has been replaced, or is about to be
let replaced = 0; // of those, the ones that are done
let rotation = null;

async function request(method, path, { body, signal } = {}, read = (response) => response.json()) {
  const before = replaced;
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
  if (response.status === 401 && rotations > before && path !== ROTATE) {
    await rotation; // it was sent with the old cookie
    return request(method, path, { body, signal }, read);
  }
  const data = await (response.ok ? read(response) : response.json()).catch((error) => {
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
export const put = (path, body) => request("PUT", path, { body });
export const remove = (path) => request("DELETE", path);

const ROTATE = "/api/key/rotate";

/** Replace the API key. The server gives this browser a new cookie, so calls that were under way
 * with the old one are made again. */
export async function rotateKey() {
  rotations++;
  const asked = post(ROTATE);
  rotation = asked.catch(() => {}).finally(() => { replaced = rotations; });
  return asked;
}

/** A file from the server: {blob, name}. */
export const getFile = (path, options) => request("GET", path, options, async (response) => {
  const header = response.headers.get("Content-Disposition") ?? "";
  const [, name = ""] = /filename\*=UTF-8''([^;]+)/i.exec(header) ?? [];
  return { blob: await response.blob(), name: decodeURIComponent(name) };
});

/** Path for a session's calls. */
export const sessionPath = (id, rest = "") => `/api/sessions/${encodeURIComponent(id)}${rest}`;

export const isAbort = (error) => error?.name === "AbortError";
/** Why something failed, from `{code, message}`: in the user's language if the code is known. */
export const errorText = (error, vars) => known(`error_${error?.code}`, vars) ?? ((typeof error === "string" ? error : error?.message) || t("unknown_error"));
