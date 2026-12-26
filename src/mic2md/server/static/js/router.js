// Hash router. A route is {match(path, query) -> params | null, view, nav}. A view is
// {key(params), mount(ctx, params) -> {update?, focus?, redraws?}}: a new hash with the same key calls
// update(params) instead of mounting again. `redraws(params)` says whether that takes away what is
// being edited, so that `ctx.mayLeave` is asked first.
import { isAbort } from "./api.js";
import { fill } from "./dom.js";

/** What a view gets: everything registered here is stopped when the user leaves it. */
class Context {
  #abort = new AbortController();
  constructor(el, router) {
    this.el = el;
    this.router = router;
    this.signal = this.#abort.signal;
  }
  get left() {
    return this.signal.aborted;
  }
  /** Change the address without a new history entry. */
  go(hash) {
    if (!this.left) this.router.replace(hash);
  }
  onLeave(fn) {
    if (this.left) fn();
    else this.signal.addEventListener("abort", fn, { once: true });
  }
  interval(fn, ms) {
    const id = setInterval(fn, ms);
    this.onLeave(() => clearInterval(id));
    return () => clearInterval(id);
  }
  timeout(fn, ms) {
    const id = setTimeout(fn, ms);
    this.onLeave(() => clearTimeout(id));
    return () => clearTimeout(id);
  }
  /** Resolves after `ms`; rejects with AbortError if the user leaves. */
  sleep(ms) {
    return new Promise((resolve, reject) => {
      this.timeout(resolve, ms);
      this.onLeave(() => reject(new DOMException("left", "AbortError")));
    });
  }
  /** Listen on window or document until the user leaves. */
  listen(target, name, fn) {
    target.addEventListener(name, fn, { signal: this.signal });
  }
  /** Set by a view with something to lose: resolves to whether the user may leave it. */
  mayLeave = null;
  leave() {
    this.#abort.abort();
  }
}

export class Router {
  #ctx = null;
  #instance = null;
  #key = null;
  #hash = ""; // the address of what is shown
  #asking = false;

  constructor(el, routes, { fallback, onError, onChange }) {
    Object.assign(this, { el, routes, fallback, onError, onChange, current: null });
    addEventListener("hashchange", () => this.go());
  }

  resolve() {
    const [path, query = ""] = location.hash.slice(1).split("?");
    let decoded;
    try {
      decoded = decodeURIComponent(path);
    } catch {
      return this.fallback;
    }
    for (const route of this.routes) {
      const params = route.match(decoded, new URLSearchParams(query));
      if (params) return { ...route, params };
    }
    return this.fallback;
  }

  /** Show what the address says. `focus` moves focus to the new heading; `force` mounts again. */
  async go({ focus = true, force = false } = {}) {
    const route = this.resolve();
    const params = route.params ?? {};
    const key = `${route.name}:${route.view.key?.(params) ?? ""}`;
    const old = this.#ctx;
    if (old?.mayLeave && (key !== this.#key || this.#instance?.redraws?.(params))) {
      if (this.#asking) return; // the answer takes care of the newest address
      this.#asking = true;
      const yes = await old.mayLeave();
      this.#asking = false;
      if (old.left) return;
      if (yes) {
        const ask = old.mayLeave;
        old.mayLeave = null;
        await this.go({ focus });
        if (!old.left) old.mayLeave = ask; // another part of the same page
        return;
      }
      if (location.hash !== this.#hash) history.pushState(null, "", this.#hash || "#");
      return;
    }
    this.current = route;
    this.#hash = location.hash;
    this.onChange(route);
    if (!force && key === this.#key && this.#instance?.update) {
      this.#instance.update(params);
      return;
    }
    this.leave();
    this.#key = key;
    // Each view draws in its own element, so a late answer can't touch the next view.
    const el = document.createElement("div");
    fill(this.el, el);
    const ctx = (this.#ctx = new Context(el, this));
    if (focus) scrollTo(0, 0);
    try {
      const instance = await route.view.mount(ctx, params);
      if (ctx.left) return;
      this.#instance = instance ?? {};
    } catch (error) {
      if (ctx.left || isAbort(error)) return;
      this.onError(ctx, error);
    }
    const lost = !document.activeElement || document.activeElement === document.body || !document.activeElement.isConnected;
    if (this.#instance?.focus?.()) return;
    if (focus && (lost || !this.el.contains(document.activeElement))) focusHeading(this.el);
  }

  /** Show the current page from the start again. */
  again(options) {
    return this.go({ ...options, force: true });
  }

  /** Change the address without a new history entry. */
  replace(hash) {
    history.replaceState(null, "", hash);
    this.go();
  }

  /** Stop the current view's timers, requests and event sources. */
  leave() {
    document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
    this.#ctx?.leave();
    this.#ctx = this.#instance = this.#key = null;
  }
}

export function focusHeading(root) {
  const heading = root.querySelector("h1");
  if (!heading) return;
  heading.tabIndex = -1;
  heading.focus({ preventScroll: true });
}

export const sessionHash = (id, tab, at) =>
  `#mote-${encodeURIComponent(id)}${tab ? `/${tab}` : ""}${at === undefined || at === null ? "" : `/${at}`}`;
export const overviewHash = (filter) => {
  const query = new URLSearchParams(Object.entries(filter).filter(([, value]) => value)).toString();
  return `#oversikt${query ? `?${query}` : ""}`;
};
