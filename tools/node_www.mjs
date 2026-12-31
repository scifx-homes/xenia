// What the panel's scripts need to load in node, outside a browser: a custom-element
// registry, an HTMLElement to extend, and fetch() that reads file: URLs (the scripts fetch
// their words, i18n/<language>.json, next to themselves). Used by check_errtext.mjs,
// check_strategy.mjs and check_i18n.mjs.
//
//   import { setup } from "./node_www.mjs";
//   const reg = setup({ lang: "en", words: { xx: "path/to/xx.json" } });
import fs from "fs";
import { fileURLToPath } from "url";

export function setup({ lang = "en", words = {} } = {}) {
  const reg = {};
  globalThis.HTMLElement = globalThis.HTMLElement || class {};
  globalThis.customElements = globalThis.customElements || {
    get: (n) => reg[n],
    define: (n, c) => { reg[n] = c; },
    whenDefined: (n) => (n === "home-assistant" ? Promise.resolve() : new Promise(() => {})),
  };
  if (!globalThis.document) globalThis.document = { documentElement: { lang } };
  globalThis.window = globalThis.window || globalThis;
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const u = new URL(String(url));
    if (u.protocol !== "file:") return realFetch(url, init);
    const name = u.pathname.split("/").pop();
    const code = name.replace(/\.json$/, "");
    const file = words[code] || fileURLToPath(new URL(u.pathname, "file://"));
    if (!fs.existsSync(file)) return { ok: false, status: 404, json: async () => ({}) };
    const text = fs.readFileSync(file, "utf8");
    return { ok: true, status: 200, json: async () => JSON.parse(text), text: async () => text };
  };
  return reg;
}
