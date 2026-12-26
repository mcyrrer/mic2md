// Finding the place in a session's text that a time or a search hit points at. The hit's words are
// kept in memory between the two pages: the address, and so the browser's history, only has the time.
const CONTAINERS = "p:not(.tr p), li, h2, h3, h4, h5, h6, td, th, pre, .tr, [data-at]";
let kept = null; // {id, tab, before, match, after}

export const remember = (place) => { kept = place; };

/** The hit that was followed to this tab, once. */
export function take(id, tab) {
  const place = kept?.id === id && kept.tab === tab ? kept : null;
  kept = null;
  return place;
}

const plain = (text) => text.replace(/^…|…$/g, "").replace(/\s+/g, " ").toLowerCase();

/** Seconds of a heading that ends with "(00:12:31)", else null. */
export function headingTime(text) {
  const m = /\((\d{1,2}):([0-5]\d):([0-5]\d)\)\s*$/.exec(text);
  return m && Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
}

/** The element in `root` that has the hit's words, or else the one for the time `at`. */
export function findPlace(root, at, place) {
  const all = [...root.querySelectorAll(CONTAINERS)];
  let section = null; // the last heading at or before `at`
  let best = null;
  let now = null;
  const words = place && plain(place.match).trim();
  const around = place && [plain(place.before).slice(-24) + plain(place.match), plain(place.match) + plain(place.after).slice(0, 24)];
  for (const el of all) {
    if (/^H\d$/.test(el.tagName)) {
      const time = headingTime(el.textContent);
      if (time !== null) now = time;
      if (time !== null && at !== null && (time <= at || !section)) section = el;
    }
    if (!words) continue;
    const text = plain(el.textContent);
    if (!text.includes(words)) continue;
    const own = el.dataset.at === undefined ? now : Number(el.dataset.at);
    const score = 1 + around.filter((part) => text.includes(part)).length + (at !== null && own === at ? 1.5 : 0);
    if (!best || score > best.score || (score === best.score && best.el.contains(el))) best = { el, score };
  }
  return best?.el ?? (at === null ? null : all.find((el) => Number(el.dataset.at ?? NaN) === at) ?? section);
}

/** Colour the hit's words in `el`, without changing the page. Gives where they are. */
export function highlight(el, words) {
  globalThis.CSS?.highlights?.delete("found");
  if (!words?.trim()) return null;
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  const pattern = words.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
  const found = new RegExp(pattern, "iu").exec(nodes.map((n) => n.data).join(""));
  if (!found) return null;
  const range = new Range();
  let start = 0;
  for (const node of nodes) {
    const end = start + node.data.length;
    if (found.index >= start && found.index < end) range.setStart(node, found.index - start);
    const last = found.index + found[0].length;
    if (last > start && last <= end) range.setEnd(node, last - start);
    start = end;
  }
  if (globalThis.Highlight && CSS.highlights) CSS.highlights.set("found", new Highlight(range));
  return range;
}
