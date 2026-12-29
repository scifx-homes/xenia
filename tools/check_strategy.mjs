// Runs www/strategy.js outside a browser on a xenia/received answer and prints
// what "Shared with me" would show, as JSON. Used by e2e_xenia.py.
//
//   node tools/check_strategy.mjs received.json
import fs from "fs";
import path from "path";
import { fileURLToPath, pathToFileURL } from "url";

const here = path.dirname(fileURLToPath(import.meta.url));
const recv = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));

const reg = {};
globalThis.HTMLElement = class {};
globalThis.window = globalThis;
globalThis.customElements = {
  get: (n) => reg[n],
  define: (n, c) => { reg[n] = c; },
  // Home Assistant has started
  whenDefined: (n) => (n === "home-assistant" ? Promise.resolve() : new Promise(() => {})),
};
await import(pathToFileURL(path.join(here, "..", "custom_components", "xenia", "www", "strategy.js")).href);
const S = globalThis.__xeniaStrategy;
const out = await S.generate({ callWS: async () => recv });
const cardsOf = (v) => (v.sections || []).flatMap((s) => s.cards).concat(v.cards || []);
console.log(JSON.stringify({
  views: out.views.map((v) => ({
    title: v.title, path: v.path, type: v.type || null,
    cards: cardsOf(v).map((c) => ({ type: c.type, entity: c.entity || null, entities: c.entities || null,
      title: c.title || null, link_id: c.link_id || null, open_path: c.open_path || null })),
  })),
  facts: recv.links.map((l) => S.facts(l)),
}));
