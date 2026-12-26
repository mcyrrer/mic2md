// The timeline of a session: sections, decisions, actions and notes with a time, as stations on a
// line. On a wide page one track per kind, as a map; on a narrow one a list with the texts.
import { fill, h, keepFocus, serverHtml } from "./dom.js";
import { clock } from "./format.js";
import { plural, t } from "./i18n.js";
import { headingTime } from "./place.js";
import { sessionHash } from "./router.js";

const KINDS = ["section", "decision", "action", "note"];
const SVG = "http://www.w3.org/2000/svg";
const [GAP, TRACK, LEFT, SIDE] = [30, 60, 132, 28]; // px: between stations, between tracks, margins
const MAP_FROM = 620; // px: a narrower page gets the list

let opened = null; // whether the user wants to see it, until the page is closed

const sectionsOf = (s) => (s.polished ? [...serverHtml(s.body_html).querySelectorAll("h1, h2, h3, h4, h5, h6")] : [])
  .map((el) => ({ kind: "section", at: headingTime(el.textContent), text: el.textContent.replace(/\s*\([\d:]+\)\s*$/, "") })).filter(({ at }) => at !== null);

/** [{kind, at, text, done?}] in the order of time, and how many have none. */
export function stations(s) {
  const events = [["decision", s.decisions], ["action", s.actions], ["note", s.notes]]
    .flatMap(([kind, items]) => items.map((item) => ({ kind, at: item.at ?? null, text: item.text, done: item.done })));
  const timed = [...sectionsOf(s), ...events.filter(({ at }) => at !== null)];
  timed.sort((a, b) => a.at - b.at || KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind));
  return { timed, untimed: events.length - timed.filter(({ kind }) => kind !== "section").length };
}

export function timeline(ctx, { again }) {
  let list = [];
  let key = "";
  let duration = 1;
  let language = "";
  let current = -1; // that the page shows
  let active = 0; // that the Tab key goes to
  const line = document.createElementNS(SVG, "svg");
  line.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG, "path");
  line.append(path);
  const names = h("div", { class: "tracks", "aria-hidden": "true" });
  const stops = h("ol");
  const map = h("div", { class: "map" }, line, names, stops);
  const caption = h("p", { class: "caption", "aria-hidden": "true" });
  const summary = h("summary", { onclick: () => { opened = !el.open; } });
  const more = h("p", { class: "dim" });
  const el = h("details", { id: "timeline", hidden: true, open: opened ?? innerWidth > 760, ontoggle: () => place() }, summary,
    h("nav", { "aria-label": t("timeline") }, h("p", { class: "sr" }, t("timeline_keys")), h("div", { class: "scroller" }, map), caption), more);

  function update(s, { tab, at }) {
    const found = stations(s);
    const next = JSON.stringify([found, s.original !== null]);
    if (next !== key) {
      key = next;
      list = found.timed;
      duration = Math.max(1, s.duration ?? 0, ...list.map((station) => station.at));
      language = s.language;
      active = 0;
      el.hidden = !list.length;
      fill(summary, h("span", { class: "h2" }, t("timeline")), " ", h("small", null, plural("timeline_count", list.length)));
      more.textContent = found.untimed ? plural("timeline_untimed", found.untimed) : "";
      keepFocus(() => fill(stops, list.map((station, i) => stop(s, station, i))));
    }
    // Several can share a time: then it is the one that was followed.
    const here = (i) => list[i]?.at === at && list[i].tab === tab;
    current = here(active) ? active : list.findIndex((_, i) => here(i));
    if (current >= 0) active = current;
    mark();
    place();
  }

  function stop(s, station, i) {
    const { kind, at, text, done } = station;
    station.tab = kind === "section" || !s.original?.length ? "putsad" : "original";
    const href = sessionHash(s.id, station.tab, at);
    const show = () => say(i);
    return h("li", { class: `k-${kind}` }, h("a", { id: `stop-${i}`, href, onclick: (e) => {
      active = i;
      if (href !== location.hash || e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault(); // the address is the same, so nothing would happen
      again();
    }, onfocus: () => {
      active = i;
      mark();
      show();
    }, onmouseenter: show, onmouseleave: () => say(active) },
    h("span", { class: "ts" }, clock(at)), " ", h("small", null, t(`kind_${kind}`), done && ` (${t("status_done")})`), " ", h("span", { lang: language, class: "what" }, text)));
  }

  function mark() {
    [...stops.children].forEach(({ firstChild: link }, i) => {
      link.tabIndex = i === active ? 0 : -1;
      if (i === current) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
    say(active);
  }

  /** On the map the texts don't fit, so the one in question is below it. */
  function say(i) {
    const station = list[i];
    if (station) fill(caption, h("span", { class: "ts" }, clock(station.at)), h("span", null, h("small", null, t(`kind_${station.kind}`)), " ", h("span", { lang: language }, station.text)));
  }

  /** Put the stations where their times are, without letting two of a kind cover each other. */
  function place() {
    const width = map.parentElement.clientWidth;
    if (!el.open || el.hidden || !width) return;
    const wide = width >= MAP_FROM;
    el.classList.toggle("wide", wide);
    const kinds = KINDS.filter((kind) => list.some((station) => station.kind === kind));
    fill(names, wide && kinds.map((kind, i) => {
      const name = h("span", null, t(`lane_${kind}`));
      name.style.top = `${(i + 0.5) * TRACK}px`;
      return name;
    }));
    if (!wide) {
      map.style.width = map.style.height = "";
      return;
    }
    const most = Math.max(...kinds.map((kind) => list.filter((station) => station.kind === kind).length));
    const full = Math.max(width, LEFT + SIDE + (most - 1) * GAP);
    map.style.width = `${full}px`;
    map.style.height = `${kinds.length * TRACK}px`;
    const points = list.map((station) => ({ x: LEFT + ((full - LEFT - SIDE) * station.at) / duration, y: (kinds.indexOf(station.kind) + 0.5) * TRACK }));
    for (const kind of kinds) {
      const row = points.filter((_, i) => list[i].kind === kind);
      row.forEach((p, i) => { p.x = Math.max(p.x, i ? row[i - 1].x + GAP : LEFT); });
      row.reverse().forEach((p, i) => { p.x = Math.min(p.x, i ? row[i - 1].x - GAP : full - SIDE); });
    }
    [...stops.children].forEach((stopEl, i) => {
      stopEl.style.left = `${points[i].x}px`;
      stopEl.style.top = `${points[i].y}px`;
    });
    // Along the track, then at 45 degrees to the next one, like a map of an underground.
    path.setAttribute("d", points.map(({ x, y }, i) => {
      if (!i) return `M${x} ${y}`;
      const from = points[i - 1];
      const slope = Math.abs(y - from.y);
      return `${x - from.x > slope ? `H${x - slope}` : ""}L${x} ${y}`;
    }).join(""));
    line.setAttribute("viewBox", `0 0 ${full} ${kinds.length * TRACK}`);
  }

  stops.addEventListener("keydown", (e) => {
    const next = { ArrowRight: active + 1, ArrowDown: active + 1, ArrowLeft: active - 1, ArrowUp: active - 1, Home: 0, End: list.length - 1 }[e.key];
    if (next === undefined || e.altKey || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    stops.children[Math.min(list.length - 1, Math.max(0, next))].firstChild.focus();
  });
  const watcher = new ResizeObserver(place);
  watcher.observe(el);
  ctx.onLeave(() => watcher.disconnect());

  return { el, update };
}
