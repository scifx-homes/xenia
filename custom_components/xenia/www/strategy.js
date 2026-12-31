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
 * Only Home Assistant's own cards arrive here: the other home's HACS cards are
 * turned into built-in cards showing the same devices, on both sides.
 *
 * Also defines the card `custom:xenia-share-info`, used above each share. It reads
 * xenia/received itself, so its status stays current while the page is open.
 * Text from the other home is only ever set as text.
 *
 * Its words are in i18n/<language>.json (i18n.js, docs/TRANSLATING.md). This file is
 * loaded on every page of Home Assistant, so the words are fetched only when the dashboard
 * is drawn: generate() (and the info card) wait for them, in hass.language.
 */
const VERSION_Q = new URL(import.meta.url).search;
let wordsIn = null;
function words(language) {
  if (!wordsIn) {
    wordsIn = import(new URL(`./i18n.js${VERSION_Q}`, import.meta.url).href).then(() => globalThis.XeniaI18n.load(
      new URL("./i18n/", import.meta.url).href, VERSION_Q, globalThis.XeniaI18n.guess()));
  }
  return wordsIn.then(() => (language ? globalThis.XeniaI18n.use(language) : globalThis.XeniaI18n.lang));
}
const tr = (key, vars) => (globalThis.XeniaI18n ? globalThis.XeniaI18n.t(key, vars) : key);
const dateLocale = () => (globalThis.XeniaI18n ? globalThis.XeniaI18n.locale : undefined);   // dates in hass.language
const lazy = (fn) => {
  let table = null;
  return () => (table || (table = globalThis.XeniaI18n.lazy(fn)))();
};
const STATUS = lazy(() => ({
  live: [tr("dashboard.connected"), "ok"], connecting: [tr("dashboard.connecting"), "muted"], offline: [tr("dashboard.offline"), "warn"],
  revoked: [tr("dashboard.turned_off"), "bad"], expired: [tr("dashboard.ended"), "bad"], used_up: [tr("dashboard.used_up"), "bad"],
  not_yet: [tr("dashboard.not_open_yet"), "muted"], invalid: [tr("dashboard.no_longer_valid"), "bad"], wrong_home: [tr("dashboard.stopped"), "bad"],
  signed_out: [tr("dashboard.signed_out"), "bad"], not_loaded: [tr("dashboard.not_connected"), "warn"],
}));
const EVERY = lazy(() => ({ 5: tr("dashboard.every_5_s"), 30: tr("dashboard.every_30_s"), 60: tr("dashboard.every_minute"), 300: tr("dashboard.every_5_minutes") }));
const HOURS = lazy(() => ({ 1: tr("dashboard.the_last_hour"), 24: tr("dashboard.the_last_24_hours"), 168: tr("dashboard.the_last_7_days"), 720: tr("dashboard.the_last_30_days") }));

const titleOf = (l) => l.title || l.label || l.home || tr("dashboard.shared_home");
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
  return Number.isFinite(t) ? new Date(t).toLocaleString(dateLocale(), { dateStyle: "medium", timeStyle: "short" }) : null;
}
function ago(iso) {
  const t = iso ? Date.parse(iso) : NaN;
  if (!Number.isFinite(t)) return null;
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return tr("dashboard.just_now");
  if (s < 3600) return tr("dashboard.round_min_ago", { m: Math.round(s / 60) });
  if (s < 86400) return tr("dashboard.round_h_ago", { h: Math.round(s / 3600) });
  return when(iso);
}

/** Facts about one share, as [label, text] pairs. Exported for tests. */
function facts(l) {
  const out = [];
  if (l.home) out.push([tr("dashboard.from"), l.home + (l.label && l.label !== l.home ? ` · “${l.label}”` : "")]);
  const n = l.shared || (l.entity_ids || []).length;
  const c = l.can_control || 0;
  out.push([tr("dashboard.access"), c === 0 ? tr("dashboard.see_only_n_shared", { n }) : c === n ? tr("dashboard.you_can_control_all_n", { n }) : tr("dashboard.you_can_control_c_of_n", { c: c, n })]);
  out.push([tr("dashboard.until"), l.until ? when(l.until) || tr("dashboard.set_by_the_owner") : tr("dashboard.no_end_set")]);
  const h = l.history;
  out.push([tr("dashboard.history"), !h ? tr("dashboard.not_shared") : h.rolling_hours ? (HOURS()[h.rolling_hours] || tr("dashboard.the_last_rolling_hours_hours", { rolling_hours: h.rolling_hours })).replace(/^./, (ch) => ch.toUpperCase())
    : tr("dashboard.date_to_date2", { date: new Date(h.from * 1000).toLocaleDateString(dateLocale()), date2: new Date(h.to * 1000).toLocaleDateString(dateLocale()) })]);
  if (l.every) out.push([tr("dashboard.updates"), EVERY()[l.every] || tr("dashboard.every_every_s", { every: l.every })]);
  if (l.public) out.push([tr("dashboard.link"), tr("dashboard.public_anyone_with_it_can_see")]);
  if (l.signed_in_as) out.push([tr("dashboard.signed_in_as"), l.signed_in_as]);
  const u = ago(l.updated);
  if (u) out.push([tr("dashboard.last_news"), u]);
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
    if (!this._words) {     // drawn by the dashboard, the words are in already; on its own, wait for them
      this._words = words(hass && hass.language).then(() => this._paint(this._last || this._cfg.link || null));
    }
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
    this._last = l;
    if (!this._card) return;
    const kids = [];
    const top = document.createElement("div");
    top.className = "top";
    const name = document.createElement("div");
    name.className = "name";
    name.textContent = l ? titleOf(l) : tr("dashboard.shared_home");
    const [st, cls] = (l && STATUS()[l.status]) || [tr("dashboard.not_connected"), "warn"];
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
      b.textContent = tr("dashboard.open");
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

/* ------------------------------------------------------------- the pages */
const slim = (l) => { const { view, cards, entity_ids, ...rest } = l; return { ...rest, shared: l.shared || (entity_ids || []).length }; };

function sharePage(l, i) {
  const info = { type: "custom:xenia-share-info", link_id: l.link_id, link: slim(l) };
  const page = { title: titleOf(l), path: pathOf(l, i) };
  const v = l.view;
  if (v && Array.isArray(v.sections) && v.sections.length) {
    page.type = "sections";
    if (v.max_columns) page.max_columns = v.max_columns;
    page.sections = [{ type: "grid", column_span: v.max_columns || 4, cards: [info] },
      ...v.sections.map((s) => ({ ...s, cards: s.cards || [] }))];
  } else {
    const cards = v && Array.isArray(v.cards) && v.cards.length ? v.cards : (l.cards || []);
    page.cards = [info, ...cards];
    if (v && v.type && v.type !== "sections") page.type = v.type;
  }
  if (v && Array.isArray(v.badges) && v.badges.length) page.badges = v.badges;
  return page;
}

function overview(links) {
  return {
    title: tr("dashboard.all_shares"), path: "all", icon: "mdi:home-group",
    cards: links.map((l, i) => ({ type: "custom:xenia-share-info", link_id: l.link_id, link: slim(l), open_path: pathOf(l, i) })),
  };
}

function note(text) {
  return { title: tr("dashboard.shared_with_me"), views: [{ title: tr("dashboard.shared_with_me"), path: "none",
    cards: [{ type: "heading", heading: text, heading_style: "subtitle" }] }] };
}

async function generate(hass) {
  await words(hass && hass.language);
  let links;
  try {
    links = (await hass.callWS({ type: "xenia/received" })).links || [];
  } catch (_e) {
    return note(tr("dashboard.xenia_is_not_running_on_this"));
  }
  if (!links.length) return note(tr("dashboard.nothing_is_shared_with_this_home"));
  const pages = links.map((l, i) => sharePage(l, i));
  return { title: tr("dashboard.shared_with_me"), views: links.length > 1 ? [overview(links), ...pages] : pages };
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
window.__xeniaStrategy = { generate, facts };   // for tests
