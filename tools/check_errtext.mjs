// Runs www/panel.js outside a browser and feeds its error paths every shape of error the
// panel can catch. Prints one JSON line per check: {"name", "ok", "got"}. Used by
// tools/check_errors.py, which also reads the source for paths this cannot reach.
//
//   node tools/check_errtext.mjs [path to custom_components/xenia]
import path from "path";
import { fileURLToPath, pathToFileURL } from "url";

const here = path.dirname(fileURLToPath(import.meta.url));
const pkg = process.argv[2] || path.join(here, "..", "custom_components", "xenia");

const reg = {};
globalThis.HTMLElement = class {};
globalThis.customElements = { get: (n) => reg[n], define: (n, c) => { reg[n] = c; } };
const logged = [];
console.error = (...a) => { logged.push(a); };

const { errText } = await import(pathToFileURL(path.join(pkg, "www", "panel.js")).href);
const Panel = reg["xenia-panel"];
const out = (name, ok, got) => console.log(JSON.stringify({ name, ok: !!ok, got: String(got) }));
const bad = (t) => typeof t !== "string" || !t.trim() || /\[object [A-Za-z]*\]/.test(t) || t === "undefined" || t === "null";

const FALLBACK = "Something went wrong. Details are in the Home Assistant log.";
const LOST = "Lost the connection to Home Assistant.";
class FakeEvent { constructor(type) { this.type = type; this.timeStamp = 12.5; this.target = null; this.isTrusted = true; } }
const lostReply = { type: "result", success: false, error: { code: 3, message: "Connection lost" } };

// [name, the error, what errText must answer (null: any readable text), console.error expected]
const shapes = [
  ["a string", "The share is off.", "The share is off.", false],
  ["a string with spaces around it", "  Not found.  ", "Not found.", false],
  ["an empty string", "", FALLBACK, true],
  ["the string [object Object] itself", "[object Object]", FALLBACK, true],
  ["an Error", new Error("Failed to fetch"), "Failed to fetch", false],
  ["a TypeError", new TypeError("x is not a function"), "x is not a function", false],
  ["an Error with no message", new Error(""), FALLBACK, true],
  ["Home Assistant's websocket error {code, message}", { code: "invalid_link", message: "This link is not valid." },
    "This link is not valid.", false],
  ["a code with no message", { code: "need_code" }, "need_code", false],
  ["nested {error: {code, message}}", { error: { code: "not_found", message: "No such share." } }, "No such share.", false],
  ["the frontend's reply when the connection drops", lostReply, LOST, false],
  ["home-assistant-js-websocket's bare code 3 (connection lost)", 3, LOST, false],
  ["home-assistant-js-websocket's bare code 1 (cannot connect)", 1, LOST, false],
  ["home-assistant-js-websocket's bare code 2 (sign-in refused)", 2, null, false],
  ["a number that is no code", 42, FALLBACK, true],
  ["a message that is an object", { message: { code: "x", message: "Inner words." } }, "Inner words.", false],
  ["a message that is an object without words", { message: { a: 1 } }, FALLBACK, true],
  ["a message that is a number", { message: 500 }, FALLBACK, true],
  ["a message that is an array", { message: ["a", "b"] }, FALLBACK, true],
  ["a message that is [object Object] text, a code beside it", { message: "[object Object]", code: "unknown_error" },
    "unknown_error", false],
  ["a plain object", { a: 1, b: { c: 2 } }, FALLBACK, true],
  ["an empty object", {}, FALLBACK, true],
  ["an array", [1, 2], FALLBACK, true],
  ["an error inside an error inside an error", { error: { error: { error: { message: "Deep." } } } }, "Deep.", false],
  ["an object that is its own error", (() => { const o = {}; o.error = o; return o; })(), FALLBACK, true],
  ["too deep to read", { error: { error: { error: { error: { error: { error: { message: "Too deep." } } } } } } }, FALLBACK, true],
  ["an Event (websocket error)", typeof Event !== "undefined" ? new Event("error") : new FakeEvent("error"), LOST, false],
  ["an event-like object (close)", new FakeEvent("close"), LOST, false],
  ["a websocket close event with a code", Object.assign(new FakeEvent("close"), { code: 1006, reason: "" }), LOST, false],
  ["null", null, FALLBACK, true],
  ["undefined", undefined, FALLBACK, true],
  ["true", true, FALLBACK, true],
  ["false", false, FALLBACK, true],
  ["a function", () => 1, FALLBACK, true],
  ["a Symbol", Symbol("x"), FALLBACK, true],
  ["an object whose message getter throws", { get message() { throw new Error("no"); } }, null, null],
  ["an object with a toString", { toString: () => "Custom words." }, FALLBACK, true],
];
for (const [name, e, want, logs] of shapes) {
  let got;
  const before = logged.length;
  try { got = errText(e); } catch (x) { got = `THREW ${x && x.message}`; }
  const ok = !bad(got) && !String(got).startsWith("THREW") && (want === null || got === want)
    && (logs === null || (logged.length > before) === logs);
  out(`errText: ${name}`, ok, got);
}
out("errText: what it can't read goes to the console with the raw error",
  (() => { const o = { odd: 7 }; const n = logged.length; errText(o); return logged.length === n + 1 && logged[n][1] === o; })(), "");

// ---- the panel's banner, toast and the Received tab, with a fake Home Assistant
function fakePanel(callWS) {
  const p = Object.create(Panel.prototype);
  const sent = [];
  p._hass = { callWS: async (m) => { sent.push(m); return callWS(m); } };
  p._banner = { hidden: true };
  p._bannerMsg = { textContent: "" };
  p._tab = "received";
  return { p, sent };
}
const okWS = async (m) => (m.type === "xenia/panel_error" ? { ok: true } : {});
const tick = () => new Promise((r) => setTimeout(r, 0));

for (const [name, e] of shapes) {
  const { p } = fakePanel(okWS);
  p._showError(e);
  if (e === null || e === undefined || e === false || e === "") {
    out(`banner: nothing to show for ${name}`, p._banner.hidden, p._bannerMsg.textContent);
    continue;
  }
  const t = p._bannerMsg.textContent;
  out(`banner: ${name}`, !p._banner.hidden && !bad(t), t);
  const { p: p2 } = fakePanel(okWS);
  p2._showError(e, "Could not do it");
  const t2 = p2._bannerMsg.textContent;
  out(`banner names what failed: ${name}`, !bad(t2) && t2.startsWith("Could not do it: "), t2);
}

{
  const { p, sent } = fakePanel(okWS);
  p._showError(lostReply, "Could not load your shares");
  await tick();
  out("banner: the dropped connection, said plainly", p._bannerMsg.textContent ===
    "Could not load your shares: Lost the connection to Home Assistant.", p._bannerMsg.textContent);
  const r = sent.find((m) => m.type === "xenia/panel_error");
  out("banner: the failure is written to the Home Assistant log", r && r.what === "Could not load your shares"
    && r.text === LOST && r.tab === "received" && /"code":3/.test(r.detail), JSON.stringify(r));
  p._showError(lostReply, "Could not load your shares");
  await tick();
  out("the same failure is logged once a minute, not on every poll",
    sent.filter((m) => m.type === "xenia/panel_error").length === 1, sent.length);
}
{
  // connection down: the log line waits, and goes with the next good answer
  let up = false;
  const { p, sent } = fakePanel(async (m) => { if (!up) throw lostReply; return m.type === "xenia/panel_error" ? { ok: true } : {}; });
  p._showError({ odd: 1 }, "Could not try again");
  await tick(); await tick();
  out("a log line while the connection is down is kept", (p._reports || []).length === 1, (p._reports || []).length);
  up = true;
  await p._flushReports();
  out("...and sent once it is back", (p._reports || []).length === 0
    && sent.filter((m) => m.type === "xenia/panel_error").length === 2, sent.length);
  // Home Assistant refuses it (an older Xenia): dropped, never stuck in front of the next
  const { p: q } = fakePanel(async (m) => { throw { code: "unknown_command", message: "Unknown command." }; });
  q._showError({ odd: 2 }, "Could not x");
  await tick(); await tick();
  out("a log line Home Assistant refuses is dropped", (q._reports || []).length === 0, (q._reports || []).length);
}
{
  // _refresh: a dropped connection names what failed; the banner goes when it comes back
  let fail = true;
  const { p } = fakePanel(okWS);
  Object.assign(p, {
    _ws: async () => { if (fail) throw lostReply; return { home: "Home", shares: [], external: null }; },
    _homeName: { textContent: "" }, _tabBtns: { shared: { textContent: "" } }, _open: new Set(),
    _reach: {}, _reachAt: Date.now(), _paintRecovery() {}, _renderShared() {}, _renderExternalNote() {},
    _tickTimes() {}, _loadReach() {},
  });
  await p._refresh();
  out("refresh: the banner names what failed (the Received tab's banner)", !p._banner.hidden &&
    p._bannerMsg.textContent === "Could not load your shares: Lost the connection to Home Assistant.", p._bannerMsg.textContent);
  fail = false;
  await p._refresh();
  out("refresh: the banner goes once the connection is back", p._banner.hidden, p._bannerMsg.textContent);
  p._showError("Could not copy. Select the link and copy it by hand.");
  await p._refresh();
  out("refresh: another failure's banner stays", !p._banner.hidden, p._bannerMsg.textContent);
}
{
  // the Received list: prefixed, readable, for every shape
  for (const [name, e] of shapes) {
    const { p } = fakePanel(okWS);
    const errEl = { textContent: "", hidden: true };
    Object.assign(p, {
      _ws: async (m) => { if (m.type === "xenia/received") throw e; return {}; },
      _recv: null, _recvList: {}, _recvSpin: {}, _recvErrEl: errEl,
    });
    await p._loadReceived();
    const t = errEl.textContent;
    out(`received list: ${name}`, !errEl.hidden && !bad(t) && t.startsWith("Could not read what was shared with this home: "), t);
  }
}
{
  // Try again on an ended connection (Received tab)
  const { p } = fakePanel(async (m) => { if (m.type === "xenia/link_retry") throw lostReply; return {}; });
  const kids = [];
  const b = { pending: false, link: { link_id: "l1", status: "revoked" }, disc: { replaceChildren: (...k) => kids.push(...k) } };
  globalThis.document = {
    createElement: (tag) => ({ tag, attrs: {}, kids: [], set className(v) {}, set textContent(v) { this.text = v; },
      addEventListener(ev, fn) { this["on" + ev] = fn; }, setAttribute(k, v) { this.attrs[k] = v; }, appendChild(k) { this.kids.push(k); } }),
    createTextNode: (t) => ({ text: t }), createElementNS: () => ({ setAttribute() {}, appendChild() {} }),
  };
  p._loadReceived = () => {};
  p._paintDisc(b);
  const again = kids.find((k) => k && k.text === "Try again");
  if (again && again.onclick) {
    await again.onclick({ currentTarget: {} });
    await tick();
  }
  out("Try again: the banner names what failed", !!again && p._bannerMsg.textContent ===
    "Could not try again: Lost the connection to Home Assistant.", p._bannerMsg.textContent);
}
{
  // push_panel.js takes panel.js's errText
  const m = await import(pathToFileURL(path.join(pkg, "www", "push_panel.js")).href);
  out("push_panel.js loads beside panel.js", typeof m.pushBox === "function", "");
  out("panel.js lends its errText to push_panel.js", globalThis.__xeniaErrText === errText, "");
}
