// The words in node: i18n.js's tr() (placeholders, plurals, English for what a language
// lacks), and the panel and the "Shared with me" dashboard drawn in a test-only language
// (tools/i18n_test/xx.json, never shipped), then switched back to English. One JSON line
// per check: {"name", "ok", "got"}. Used by tools/check_i18n.py.
//
//   node tools/check_i18n.mjs [path to custom_components/xenia]
import fs from "fs";
import path from "path";
import { fileURLToPath, pathToFileURL } from "url";
import { setup } from "./node_www.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const pkg = process.argv[2] || path.join(here, "..", "custom_components", "xenia");
const XX = path.join(here, "i18n_test", "xx.json");
const out = (name, ok, got) => console.log(JSON.stringify({ name, ok: !!ok, got: String(got) }));
const en = JSON.parse(fs.readFileSync(path.join(pkg, "www", "i18n", "en.json"), "utf8"));
const xx = JSON.parse(fs.readFileSync(XX, "utf8"));

const reg = setup({ lang: "xx", words: { xx: XX } });
console.error = () => {};
await import(pathToFileURL(path.join(pkg, "www", "i18n.js")).href);
const I = globalThis.XeniaI18n;

// ---- the panel, in the test language (the page's lang is "xx": it loads xx.json itself)
const { errText } = await import(pathToFileURL(path.join(pkg, "www", "panel.js")).href);
out("panel: the words it loaded are the page's language", I.lang === "xx", I.lang);
const lost = { type: "result", success: false, error: { code: 3, message: "Connection lost" } };
out("panel: a translated word", errText(lost) === xx.common.lost_the_connection_to_home_assistant, errText(lost));
out("panel: a word the language lacks is English", errText({}) === en.common.something_went_wrong_details_are_in, errText({}));
const Panel = reg["xenia-panel"];
async function refreshBanner() {
  const p = Object.create(Panel.prototype);
  Object.assign(p, {
    _hass: { callWS: async () => ({ ok: true }) }, _banner: { hidden: true }, _bannerMsg: { textContent: "" }, _tab: "shared",
    _ws: async () => { throw lost; },
  });
  await p._refresh();
  return p._bannerMsg.textContent;
}
let b = await refreshBanner();
out("panel: a table of words (the banner's 'what failed') in the language",
  b === `${xx.common.could_not_load_your_shares}: ${xx.common.lost_the_connection_to_home_assistant}`, b);
await I.use("en");
b = await refreshBanner();
out("panel: switched back to English, the same banner is English again",
  b === "Could not load your shares: Lost the connection to Home Assistant.", b);

// ---- the panel follows hass.language: in English now, a user who reads xx gets it drawn in xx
{
  await I.use("en");
  const p = Object.create(Panel.prototype);
  const drawn = [];
  Object.assign(p, { _build() { this._built = true; drawn.push(I.lang); }, _refresh() {}, _updateLive() {}, _watchConn() {} });
  p.hass = { language: "xx", callWS: async () => ({}) };
  out("panel: a user in another language is not drawn in English first", drawn.length === 0, drawn.join());
  await p._langWait;
  out("panel: ...but once its words are in, in that language", drawn.join() === "xx", drawn.join());
  const q = Object.create(Panel.prototype);
  const drawnQ = [];
  Object.assign(q, { _build() { this._built = true; drawnQ.push(I.lang); }, _refresh() {}, _updateLive() {}, _watchConn() {} });
  q.hass = { language: "xx", callWS: async () => ({}) };
  out("panel: a user in the language already loaded is drawn at once", drawnQ.join() === "xx", drawnQ.join());
  let re = 0;
  q._relang = () => { re += 1; };
  q.hass = { language: "en", callWS: async () => ({}) };
  await new Promise((r) => setTimeout(r, 20));
  out("panel: Home Assistant switched language: drawn again in it", re === 1 && I.lang === "en", `${re} ${I.lang}`);
  q.hass = { language: "en", callWS: async () => ({}) };
  await new Promise((r) => setTimeout(r, 20));
  out("panel: a hass update in the same language draws nothing again", re === 1, re);
}

// ---- Home Assistant sets hass before the element is defined (the panel waits for its words)
{
  const p = Object.create(Panel.prototype);
  const doc = globalThis.document;
  globalThis.document = { ...doc, addEventListener() {}, removeEventListener() {}, visibilityState: "hidden" };
  let built = 0;
  Object.assign(p, { _build() { this._built = true; built += 1; }, _refresh() {}, _updateLive() {}, _watchConn() {},
    _startRecvPoll() {} });
  Object.defineProperty(p, "hass", { value: { language: "en", callWS: async () => ({}) }, writable: true, configurable: true, enumerable: true });
  p.connectedCallback();
  clearInterval(p._timer);
  globalThis.document = doc;
  out("panel: a hass set before the element was defined reaches its setter", p._hass && p._hass.language === "en" && built === 1
    && !Object.prototype.hasOwnProperty.call(p, "hass"), `${!!p._hass} ${built}`);
}

// ---- "Shared with me": facts in xx, then English (generate() switches to hass.language)
await import(pathToFileURL(path.join(pkg, "www", "strategy.js")).href);
const S = globalThis.__xeniaStrategy;
const link = { home: "Home A", shared: 3, can_control: 0, entity_ids: ["a", "b", "c"], links: [] };
await I.use("xx");
let f = S.facts(link);
out("dashboard: facts in the language", f[0][0] === xx.dashboard.from && f[1][1] === "[xx] 3 shared, see only", JSON.stringify(f.slice(0, 2)));
out("dashboard: and English where it has no words", f[1][0] === en.dashboard.access, f[1][0]);
await S.generate({ language: "en", callWS: async () => ({ links: [] }) }, () => false);
f = S.facts(link);
out("dashboard: generate() follows hass.language", I.lang === "en" && f[0][0] === "From" && f[1][1] === en.dashboard.see_only_n_shared.replace("{n}", "3"), JSON.stringify(f.slice(0, 2)));

// ---- dates and times follow the language asked for, even where its words are English
{
  Object.defineProperty(globalThis, "navigator", { value: { language: "en-GB", languages: ["en-GB", "en"] }, configurable: true });
  const until = "2027-03-04T18:05:00Z";
  const fmt = (loc) => new Date(until).toLocaleString(loc, { dateStyle: "medium", timeStyle: "short" });
  await S.generate({ language: "de-AT", callWS: async () => ({ links: [] }) });
  const u = S.facts({ ...link, until }).find(([k]) => k === en.dashboard.until);
  out("dates: a de-AT profile has de-AT dates, with English words (no de.json)",
    I.lang === "en" && I.locale === "de-AT" && u && u[1] === fmt("de-AT") && fmt("de-AT") !== fmt("en-US"), JSON.stringify(u));
  await I.use("en");
  out("dates: English asked, an en-GB browser: the browser's own dates, as before", I.lang === "en" && I.locale === undefined, I.locale);
  await I.use("de");
  out("dates: German asked, an en-GB browser: German dates", I.locale === "de", I.locale);
  await I.use("xx");
  out("dates: a code no browser knows (the test language) leaves dates to the browser", I.lang === "xx" && I.locale === undefined, I.locale);
}

// ---- the phone page: words the home put into the page
{
  const words = { en: { page: { paused_note: "paused" }, page_announce: en.page_announce }, xx: { page: xx.page, page_announce: xx.page_announce } };
  globalThis.document = { getElementById: (id) => (id === "xenia-words" ? { textContent: JSON.stringify({ lang: "xx", words }) } : null), documentElement: { lang: "xx" } };
  const l = I.pageWords();
  out("page: the language the home chose", l === "xx" && I.t("page.paused_note") === "[xx] paused", I.t("page.paused_note"));
  out("page: a plural in it", I.t("page_announce.typed_messages_only", { names: "Kitchen", n: 1 }) === "[xx] Kitchen: typed only (one)",
    I.t("page_announce.typed_messages_only", { names: "Kitchen", n: 1 }));
  out("page: English for what it lacks", I.t("page_announce.speakers") === en.page_announce.speakers, I.t("page_announce.speakers"));
  globalThis.document = { getElementById: () => ({ textContent: "{not json" }), documentElement: {} };
  out("page: unreadable words mean English, never a broken page", I.pageWords() === "en" && I.t("page.paused_note") === "paused", I.lang);
}

// ---- tr() on its own
I._set("en", { g: { hi: "Hello {name}", n_things: { one: "{n} thing", other: "{n} things" }, only_en: "English only" } });
I._set("yy", { g: { hi: "Hallo {name}", n_things: { one: "{n} Ding", other: "{n} Dinge" } } });
await I.use("en");
out("tr: English, with a placeholder", I.t("g.hi", { name: "Sam" }) === "Hello Sam", I.t("g.hi", { name: "Sam" }));
out("tr: a plural, one", I.t("g.n_things", { n: 1 }) === "1 thing", I.t("g.n_things", { n: 1 }));
out("tr: a plural, other", I.t("g.n_things", { n: 3 }) === "3 things", I.t("g.n_things", { n: 3 }));
out("tr: a plural, zero is other in English", I.t("g.n_things", { n: 0 }) === "0 things", I.t("g.n_things", { n: 0 }));
await I.use("yy");
out("tr: switched to another language", I.lang === "yy" && I.t("g.hi", { name: "Sam" }) === "Hallo Sam", I.t("g.hi", { name: "Sam" }));
out("tr: its plural", I.t("g.n_things", { n: 2 }) === "2 Dinge", I.t("g.n_things", { n: 2 }));
out("tr: a key the language lacks falls back to English", I.t("g.only_en") === "English only", I.t("g.only_en"));
out("tr: a missing placeholder stays visible, never 'undefined'", I.t("g.hi") === "Hallo {name}" &&
  I.t("g.hi", { other: 1 }) === "Hallo {name}" && I.t("g.hi", { name: undefined }) === "Hallo {name}" &&
  I.t("g.hi", { name: null }) === "Hallo {name}", I.t("g.hi", { name: undefined }));
out("tr: a key nobody has shows the key (check_i18n.py keeps this from shipping)", I.t("g.nope") === "g.nope", I.t("g.nope"));
await I.use("yy-CH");
out("tr: yy-CH uses yy", I.lang === "yy", I.lang);
await I.use("en-GB");
out("tr: en-GB uses English", I.lang === "en", I.lang);
{
  let made = 0;
  const T = I.lazy(() => { made += 1; return [I.t("g.hi", { name: "x" })]; });
  T(); T();
  await I.use("yy");
  const after = T()[0];
  out("lazy(): a table is made once per language, and again after a switch", made === 2 && after === "Hallo x", `${made} ${after}`);
}

