import { h } from "./dom.js";
import { known, lang, plural, t } from "./i18n.js";

const locale = () => (lang === "sv" ? "sv-SE" : "en-GB");
const two = (n) => String(n).padStart(2, "0");

/** Seconds as HH:MM:SS. */
export function clock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${two(Math.floor(s / 3600))}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
}

function format(iso, options) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : new Intl.DateTimeFormat(locale(), options).format(date);
}

export function day(iso) {
  const date = new Date(iso);
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  const text = format(iso, { weekday: "long", day: "numeric", month: "long", year });
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export const time = (iso) => format(iso, { hour: "2-digit", minute: "2-digit" });
/** A number as it is written in a field: nothing that has to be read again is left out or added. */
export const numberText = (n) => (lang === "sv" ? String(n).replace(".", ",") : String(n));

/** What somebody typed as a number, with spaces or, in English, commas between thousands. Undefined if it isn't one. */
export function parseNumber(text) {
  let plain = text.trim().replace(/(\d)\s(?=\d{3}(\D|$))/g, "$1");
  if (lang === "en" && /^-?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$/.test(plain)) plain = plain.replaceAll(",", "");
  const value = Number(plain.replace(",", "."));
  return plain && Number.isFinite(value) ? value : undefined;
}

export const number = (n) => new Intl.NumberFormat(locale()).format(n);

export function duration(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 60) return t("minutes", { n: minutes });
  return t("hours", { h: Math.floor(minutes / 60), m: minutes % 60 });
}

/** Title for lists. The server sends "" for sensitive sessions. */
export const listTitle = (item) => (item.sensitive ? t("private_title") : item.title || t("untitled"));

export const typeName = (type) => (type === "thoughts" ? t("type_thoughts") : t("type_meeting"));

/** One sentence per failed step. */
export const failedText = (steps) => steps.map((step) => t(`failed_${step}`)).join(" ");

export const openActions = (n) => plural("open_actions", n);

/** Where the text goes: the service and its model. */
export function destination({ backend, model, cloud }) {
  const name = (!cloud && known(`backend_${backend}_local`)) || known(`backend_${backend}`) || backend || t("cloud_service");
  return model ? `${name}, ${model}` : name;
}

/** Same rule as `transcriber.word_key`: case and punctuation don't matter. */
const wordKey = (word) => word.toLowerCase().replace(/[^\p{L}\p{N}_]/gu, "");

/** A line's text with the words the speech recognition was unsure of underlined. */
export function marked({ text, uncertain }) {
  const keys = new Set((uncertain ?? []).map(wordKey).filter(Boolean));
  if (!keys.size) return [text];
  const underline = (word) => h("span", { class: "unsure", title: t("uncertain") }, word, h("span", { class: "sr" }, "(?)"));
  return text.split(/(\s+)/).flatMap((chunk) => {
    // "2.4" is one word to the speech recognition, but "mötet/budgeten" may be two.
    const [, before, word, after] = /^([^\p{L}\p{N}_]*)(.*?)([^\p{L}\p{N}_]*)$/su.exec(chunk);
    if (word && keys.has(wordKey(word))) return [before, underline(word), after];
    return chunk.split(/([\p{L}\p{N}_'’-]+)/u).map((part) => (keys.has(wordKey(part)) ? underline(part) : part));
  });
}
