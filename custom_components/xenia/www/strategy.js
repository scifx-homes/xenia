/*
 * The "Shared with me" dashboard: a dashboard strategy, Home Assistant's own way
 * for an integration to generate a dashboard. Dashboard config:
 *
 *   strategy:
 *     type: custom:xenia-received
 *
 * A first tab, "All shares", with what each share is; then one tab per connected
 * share, headed by the same information, then the other home's view (already cut
 * to the share and moved onto this home's copies) or, when they shared without a
 * dashboard, one card per shared thing. Home Assistant draws every card itself.
 *
 * A card from HACS that this home does not have is shown simply instead (its
 * devices in a list), rather than as an error.
 *
 * Also defines the card `custom:xenia-share-info`, used above each share. It reads
 * xenia/received itself, so its status stays current while the page is open.
 * Text from the other home is only ever set as text.
 */
const STATUS = {
  live: ["Connected", "ok"], connecting: ["Connecting", "muted"], offline: ["Offline", "warn"],
  revoked: ["Turned off", "bad"], expired: ["Ended", "bad"], used_up: ["Used up", "bad"],
  not_yet: ["Not open yet", "muted"], invalid: ["No longer valid", "bad"], wrong_home: ["Stopped", "bad"],
  signed_out: ["Signed out", "bad"], not_loaded: ["Not connected", "warn"],
};
const EVERY = { 5: "every 5 s", 30: "every 30 s", 60: "every minute", 300: "every 5 minutes" };
const HOURS = { 1: "the last hour", 24: "the last 24 hours", 168: "the last 7 days", 720: "the last 30 days" };
const WAIT_FOR_CARDS_MS = 2500;

const titleOf = (l) => l.title || l.label || l.home || "Shared home";
const pathOf = (l, i) => "share-" + String(l.link_id || i).replace(/[^a-zA-Z0-9_-]/g, "").toLowerCase();

/* ------------------------------------------------------------ the info card */
let feed = null;   // one xenia/received read shared by every info card on the page
function readFeed(hass, fresh) {
  const now = Date.now();
  if (!feed || fresh || now - feed.at > 20000) {
    feed = { at: now, p: hass.callWS({ type: "xenia/received" }).then((r) => r.links || []).catch(() => null) };
  }
  return feed.p;
}

function when(iso) {
  const t = iso ? Date.parse(iso) : NaN;
  return Number.isFinite(t) ? new Date(t).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : null;
}
function ago(iso) {
  const t = iso ? Date.parse(iso) : NaN;
  if (!Number.isFinite(t)) return null;
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return when(iso);
}

/** Facts about one share, as [label, text] pairs. Exported for tests. */
function facts(l) {
  const out = [];
  if (l.home) out.push(["From", l.home + (l.label && l.label !== l.home ? ` · “${l.label}”` : "")]);
  const n = l.shared || (l.entity_ids || []).length;
  const c = l.can_control || 0;
  out.push(["Access", c === 0 ? `See only · ${n} shared` : c === n ? `You can control all ${n}` : `You can control ${c} of ${n}, the rest see only`]);
  out.push(["Until", l.until ? when(l.until) || "Set by the owner" : "No end set"]);
  const h = l.history;
  out.push(["History", !h ? "Not shared" : h.rolling_hours ? (HOURS[h.rolling_hours] || `the last ${h.rolling_hours} hours`).replace(/^the/, "The")
    : `${new Date(h.from * 1000).toLocaleDateString()} to ${new Date(h.to * 1000).toLocaleDateString()}`]);
  if (l.every) out.push(["Updates", EVERY[l.every] || `every ${l.every} s`]);
  if (l.public) out.push(["Link", "Public: anyone with it can see"]);
  if (l.custom_cards) out.push(["HACS cards", "Shown (turned on for this home)"]);
  if (l.signed_in_as) out.push(["Signed in as", l.signed_in_as]);
  const u = ago(l.updated);
  if (u) out.push(["Last news", u]);
  return out;
}

class XeniaShareInfo extends HTMLElement {
  setConfig(config) {
    this._cfg = config || {};
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      const style = document.createElement("style");
      style.textContent = `
        ha-card { padding: 12px 16px; }
        .top { display: flex; align-items: center; gap: 8px; justify-content: space-between; }
        .name { font-size: 1.1em; font-weight: 500; overflow-wrap: anywhere; }
        .pill { font-size: .8em; padding: 2px 10px; border-radius: 12px; white-space: nowrap;
                background: var(--secondary-background-color); color: var(--primary-text-color); }
        .pill.ok { background: rgba(67,160,71,.18); } .pill.warn { background: rgba(255,152,0,.2); }
        .pill.bad { background: rgba(219,68,55,.2); }
        dl { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 8px 0 0; font-size: .92em; }
        dt { color: var(--secondary-text-color); } dd { margin: 0; overflow-wrap: anywhere; }
        .say { margin: 8px 0 0; font-size: .92em; }
        button { margin-top: 10px; font: inherit; color: var(--primary-color); background: none;
                 border: 1px solid var(--divider-color); border-radius: 8px; padding: 6px 12px; cursor: pointer; }`;
      this._card = document.createElement("ha-card");
      this.shadowRoot.append(style, this._card);
    }
    this._paint(this._cfg.link || null);
  }

  set hass(hass) {
    this._hass = hass;
    const now = Date.now();
    // The link's Connection sensor changes the moment the link does: ask again then, not 20 s later.
    const id = String(this._cfg.link_id);
    const conn = Object.values(hass.states || {}).find((st) => st.attributes && String(st.attributes.link_id) === id
      && st.entity_id.startsWith("sensor."));
    const moved = conn && conn.state !== this._connState;
    if (conn) this._connState = conn.state;
    if (!moved && this._asked && now - this._asked < 20000) return;
    this._asked = now;
    readFeed(hass, moved).then((links) => {
      if (!links) return;
      const l = links.find((x) => String(x.link_id) === String(this._cfg.link_id));
      if (l) this._paint(l);
    });
  }

  _paint(l) {
    if (!this._card) return;
    const kids = [];
    const top = document.createElement("div");
    top.className = "top";
    const name = document.createElement("div");
    name.className = "name";
    name.textContent = l ? titleOf(l) : "Shared home";
    const [st, cls] = (l && STATUS[l.status]) || ["Not connected", "warn"];
    const pill = document.createElement("span");
    pill.className = "pill " + cls;
    pill.textContent = st;
    top.append(name, pill);
    kids.push(top);
    if (l && l.status !== "live" && l.say) {
      const say = document.createElement("p");
      say.className = "say";
      say.textContent = l.say;
      kids.push(say);
    }
    if (l) {
      const dl = document.createElement("dl");
      for (const [k, v] of facts(l)) {
        const dt = document.createElement("dt");
        dt.textContent = k;
        const dd = document.createElement("dd");
        dd.textContent = v;
        dl.append(dt, dd);
      }
      kids.push(dl);
    }
    if (this._cfg.open_path) {
      const b = document.createElement("button");
      b.textContent = "Open";
      b.addEventListener("click", () => {
        const base = location.pathname.split("/").filter(Boolean)[0] || "xenia-received";
        history.pushState(null, "", `/${base}/${this._cfg.open_path}`);
        window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
      });
      kids.push(b);
    }
    this._card.replaceChildren(...kids);
  }

  getCardSize() { return 3; }
  getGridOptions() { return { columns: "full" }; }
}

/* ------------------------------------------------- cards this home lacks */
const ENTITY_RE = /^[a-z_][a-z0-9_]*\.[a-z0-9_]+$/;
function devicesIn(node, out = []) {
  if (typeof node === "string") { if (ENTITY_RE.test(node) && !out.includes(node)) out.push(node); }
  else if (Array.isArray(node)) node.forEach((x) => devicesIn(x, out));
  else if (node && typeof node === "object") Object.entries(node).forEach(([k, v]) => { if (k !== "type") devicesIn(v, out); });
  return out;
}

function customTypes(node, out = new Set()) {
  if (Array.isArray(node)) node.forEach((x) => customTypes(x, out));
  else if (node && typeof node === "object") {
    if (typeof node.type === "string" && node.type.startsWith("custom:")) out.add(node.type.slice(7));
    Object.values(node).forEach((v) => customTypes(v, out));
  }
  return out;
}

async function missingOf(names, defined) {
  const out = new Set();
  await Promise.all([...names].map((n) => (defined(n) ? null : Promise.race([
    customElements.whenDefined(n).then(() => null),
    new Promise((r) => setTimeout(() => r(n), WAIT_FOR_CARDS_MS)),
  ]).then((x) => { if (x) out.add(x); }))));
  return out;
}

/** Cards whose custom type this home lacks -> a plain list of their devices. */
function simplify(cards, missing) {
  return (cards || []).flatMap((c) => {
    if (!c || typeof c !== "object") return [];
    const t = typeof c.type === "string" && c.type.startsWith("custom:") ? c.type.slice(7) : null;
    if (t && missing.has(t)) {
      const ents = devicesIn(c);
      if (!ents.length) return [];
      return [{ type: "entities", title: `Shown simply (this home has no “${t.replace(/[^a-z0-9_-]/gi, "")}” card)`, entities: ents }];
    }
    return Array.isArray(c.cards) ? [{ ...c, cards: simplify(c.cards, missing) }] : [c];
  });
}

/* ------------------------------------------------------------- the pages */
const slim = (l) => { const { view, cards, entity_ids, ...rest } = l; return { ...rest, shared: l.shared || (entity_ids || []).length }; };

function sharePage(l, i, missing) {
  const info = { type: "custom:xenia-share-info", link_id: l.link_id, link: slim(l) };
  const page = { title: titleOf(l), path: pathOf(l, i) };
  const v = l.view;
  if (v && Array.isArray(v.sections) && v.sections.length) {
    page.type = "sections";
    if (v.max_columns) page.max_columns = v.max_columns;
    page.sections = [{ type: "grid", column_span: v.max_columns || 4, cards: [info] },
      ...v.sections.map((s) => ({ ...s, cards: simplify(s.cards, missing) }))];
  } else {
    const cards = v && Array.isArray(v.cards) && v.cards.length ? v.cards : (l.cards || []);
    page.cards = [info, ...simplify(cards, missing)];
    if (v && v.type && v.type !== "sections") page.type = v.type;
  }
  if (v && Array.isArray(v.badges) && v.badges.length) page.badges = v.badges;
  return page;
}

function overview(links) {
  return {
    title: "All shares", path: "all", icon: "mdi:home-group",
    cards: links.map((l, i) => ({ type: "custom:xenia-share-info", link_id: l.link_id, link: slim(l), open_path: pathOf(l, i) })),
  };
}

function note(text) {
  return { title: "Shared with me", views: [{ title: "Shared with me", path: "none",
    cards: [{ type: "heading", heading: text, heading_style: "subtitle" }] }] };
}

async function generate(hass, defined = (n) => !!customElements.get(n)) {
  let links;
  try {
    links = (await hass.callWS({ type: "xenia/received" })).links || [];
  } catch (_e) {
    return note("Xenia is not running on this home.");
  }
  if (!links.length) return note("Nothing is shared with this home yet. Connect a share in Xenia.");
  const missing = await missingOf(customTypes(links.map((l) => l.view)), defined);
  const pages = links.map((l, i) => sharePage(l, i, missing));
  return { title: "Shared with me", views: links.length > 1 ? [overview(links), ...pages] : pages };
}

class XeniaReceivedStrategy extends HTMLElement {
  static async generate(_config, hass) { return generate(hass); }
}
/* Register only once Home Assistant has started. Its frontend replaces window.customElements
 * with its own registry while it loads; this file is small and often runs first (a cold load:
 * new browser, cleared cache, after an update), and an element defined in the old registry is
 * never found ("Timeout waiting for strategy element"). `home-assistant` is defined after the
 * swap, so wait for it, then use whichever registry is current. */
const defineXenia = () => {
  const reg = window.customElements;
  if (!reg.get("xenia-share-info")) reg.define("xenia-share-info", XeniaShareInfo);
  if (!reg.get("ll-strategy-dashboard-xenia-received")) reg.define("ll-strategy-dashboard-xenia-received", XeniaReceivedStrategy);
};
window.customElements.whenDefined("home-assistant").then(defineXenia);
window.__xeniaStrategy = { generate, facts, simplify };   // for tests
