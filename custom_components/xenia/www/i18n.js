/* Xenia: the words on screen, in the reader's language. No library, no build step.
 *
 *   tr(key, vars)   the text for "group.key" in the language in use, with {name}
 *                   placeholders filled from vars. A value that is {"one": .., "other": ..}
 *                   (and any other plural category the language has) is picked by vars.n.
 *                   A key missing in the language falls back to English; a key missing
 *                   in English too (a bug; tools/check_i18n.py stops it shipping) shows
 *                   the key itself.
 *
 * The words live in i18n/<language>.json (en.json is the original): {"group": {"key": text}}.
 * The panel (a module) awaits load() before it draws; the phone page reads the words the
 * home put into the page (pageWords()), so it never waits for them. Works as a classic
 * script and as a module (it only sets globalThis.XeniaI18n). */
(function () {
  "use strict";
  if (globalThis.XeniaI18n) return;
  const words = { en: {} };       // language -> "group.key" -> text or plural object
  let lang = "en";
  let asked = undefined;          // the language tag asked for ("de-AT", "en-GB"): dates and times follow it
  let gen = 0;                    // bumped whenever the words change: lazy() reads them again
  let base = null;                // where the language files are, for later switches
  let query = "";
  const loading = new Map();      // language -> promise

  function flatten(obj) {
    const out = {};
    for (const [g, keys] of Object.entries(obj || {})) {
      if (!keys || typeof keys !== "object") continue;
      for (const [k, v] of Object.entries(keys)) {
        if (typeof v === "string" || (v && typeof v === "object")) out[`${g}.${k}`] = v;
      }
    }
    return out;
  }

  function category(n) {
    try {
      return new Intl.PluralRules(lang).select(Number(n));
    } catch (_) {
      return Number(n) === 1 ? "one" : "other";
    }
  }

  function fill(text, vars) {
    if (!vars) return text;
    return text.replace(/\{(\w+)\}/g, (m, k) => (Object.prototype.hasOwnProperty.call(vars, k) &&
      vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : m));
  }

  function pickPlural(v, n, fallback) {
    if (!v || typeof v !== "object") return undefined;
    const c = category(n);
    if (typeof v[c] === "string") return v[c];
    if (Number(n) === 1 && typeof v.one === "string") return v.one;
    if (typeof v.other === "string") return v.other;
    return fallback ? pickPlural(fallback, n, null) : undefined;
  }

  function setLang(code) {
    if (code !== lang) gen += 1;
    lang = code;
    return lang;
  }

  /** A table of words made once per language: const TABS = lazy(() => [...]); TABS(). */
  function lazy(fn) {
    let v;
    let at = -1;
    return () => {
      if (at !== gen) { v = fn(); at = gen; }
      return v;
    };
  }

  function t(key, vars) {
    const mine = lang !== "en" && words[lang] ? words[lang][key] : undefined;
    const en = words.en[key];
    let v;
    if (typeof mine === "string") v = mine;
    else if (mine && typeof mine === "object") v = pickPlural(mine, vars && vars.n, en);
    if (v === undefined) {
      if (typeof en === "string") v = en;
      else if (en && typeof en === "object") v = pickPlural(en, vars && vars.n, null);
    }
    if (v === undefined) return key;
    return fill(v, vars);
  }

  /** "de-AT" -> the best language we have words for: de-AT, then de, else en. */
  function pick(code, have) {
    const c = String(code || "").trim().replace("_", "-");
    if (!c) return "en";
    const h = have || Object.keys(words);
    const exact = h.find((x) => x.toLowerCase() === c.toLowerCase());
    if (exact) return exact;
    const b = c.split("-")[0].toLowerCase();
    return h.find((x) => x.toLowerCase() === b) || "en";
  }

  /** The languages to try for a code, most specific first ("de-AT" -> ["de-AT", "de"]). */
  function candidates(code) {
    const c = String(code || "").trim().replace("_", "-");
    if (!c || !/^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$/.test(c)) return [];
    const out = [c];
    const b = c.split("-")[0].toLowerCase();
    if (b !== c) out.push(b);
    return out.filter((x) => x.toLowerCase() !== "en");
  }

  async function fetchWords(code) {
    if (words[code] && code !== "en") return true;
    if (!loading.has(code)) {
      loading.set(code, (async () => {
        try {
          const r = await fetch(`${base}${code}.json${query}`, { credentials: "same-origin" });
          if (!r.ok) return false;
          words[code] = flatten(await r.json());
          return true;
        } catch (_) {
          return false;
        }
      })());
    }
    return loading.get(code);
  }

  /** Load English and the first of `wanted` there are words for; use that one. */
  async function load(dir, q, wanted) {
    base = dir;
    query = q || "";
    if (!Object.keys(words.en).length) {
      loading.delete("en");
      const ok = await fetchWords("en");
      if (!ok) words.en = {};
      gen += 1;
    }
    return use(wanted);
  }

  /** Switch to the first language of `wanted` (a code or a list) there are words for. */
  async function use(wanted) {
    const list = (Array.isArray(wanted) ? wanted : [wanted]).filter(Boolean);
    asked = tag(list[0]);
    for (const w of list) {
      if (String(w).toLowerCase().split(/[-_]/)[0] === "en") return setLang("en");
      for (const c of candidates(w)) {
        if (base !== null && await fetchWords(c)) return setLang(c);
        if (words[c]) return setLang(c);
      }
    }
    return setLang("en");
  }

  /** The language tag dates are written in, or undefined: the browser's own. The browser's
   * own is kept when it is the same language ("en" asked, an en-GB browser: British dates,
   * as before), and when the browser cannot write dates in the one asked for. */
  function tag(code) {
    const c = String(code || "").trim().replace("_", "-");
    const b = (x) => String(x || "").toLowerCase().split("-")[0];
    try {
      if (!c || !Intl.DateTimeFormat.supportedLocalesOf([c]).length) return undefined;
      if (typeof navigator !== "undefined" && navigator.language && b(navigator.language) === b(c)) return undefined;
      return c;
    } catch (_) {
      return undefined;
    }
  }

  /** What the browser says about the reader's language, best first: the page's own
   * lang (Home Assistant sets it to the user's language), then the browser's. */
  function guess() {
    const out = [];
    try { if (typeof document !== "undefined" && document.documentElement.lang) out.push(document.documentElement.lang); } catch (_) { /* none */ }
    try { if (typeof navigator !== "undefined") out.push(...(navigator.languages || [navigator.language])); } catch (_) { /* none */ }
    return out.filter(Boolean);
  }

  /** The phone page: the home put the words into the page (#xenia-words), English and
   * the reader's language, so nothing waits. */
  function pageWords() {
    asked = undefined;            // the guest's browser writes the dates
    try {
      const n = document.getElementById("xenia-words");
      const d = n ? JSON.parse(n.textContent || "{}") : {};
      for (const [code, w] of Object.entries(d.words || {})) words[code] = flatten(w);
      setLang(d.lang && words[d.lang] ? d.lang : "en");
    } catch (_) {
      setLang("en");
    }
    gen += 1;
    return lang;
  }

  /** For tests: set words directly. */
  function _set(code, obj) { words[code] = flatten(obj); gen += 1; }

  globalThis.XeniaI18n = {
    t, lazy, load, use, pick, guess, pageWords, _set,
    get lang() { return lang; },
    // for toLocaleString() and friends: the language asked for (the panel: the Home Assistant
    // profile's), even where its words are not translated yet; undefined = the browser's own
    // (the phone page: the guest's browser).
    get locale() { return asked; },
  };
  // the phone page carries its words; the panel (no such element) loads them with load()
  try {
    if (typeof document !== "undefined" && document.getElementById("xenia-words")) pageWords();
  } catch (_) { /* not a page */ }
})();
