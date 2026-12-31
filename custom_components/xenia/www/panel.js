/* Xenia: the owner's panel.
 *
 * A plain web component (no framework, no imports, nothing from a CDN). Home
 * Assistant sets `hass`, `narrow`, `route` and `panel` on it. `hass` changes on
 * every state change in the house, so the DOM is built once per view and only
 * live text is touched on those updates. Everything that came from the server
 * or the user is put on screen with textContent, never as markup.
 */

/* ===================================================================== words
 * Every word on screen is in i18n/<language>.json, looked up with tr(key, vars)
 * (i18n.js; docs/TRANSLATING.md). English and the language Home Assistant shows
 * (the page's lang) are loaded before anything is drawn; hass.language decides. */
const VERSION_Q = new URL(import.meta.url).search;      // ?v=<version>: new words with a new Xenia
await import(new URL(`./i18n.js${VERSION_Q}`, import.meta.url).href);
const I18N = globalThis.XeniaI18n;
await I18N.load(new URL("./i18n/", import.meta.url).href, VERSION_Q, I18N.guess());
const tr = I18N.t;
const lazy = I18N.lazy;

/* ======================================================================== QR
 * A small QR Code encoder: byte mode, error correction level M, versions 1-10.
 * Follows ISO/IEC 18004. Returns a square matrix of booleans (true = dark).
 */
const QR_ECC_PER_BLOCK_M = [0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26];
const QR_BLOCKS_M = [0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5];
const QR_MAX_VERSION = 10;

function qrRawModules(ver) {
  let r = (16 * ver + 128) * ver + 64;
  if (ver >= 2) {
    const n = Math.floor(ver / 7) + 2;
    r -= (25 * n - 10) * n - 55;
    if (ver >= 7) r -= 36;
  }
  return r;
}

function qrDataCodewords(ver) {
  return Math.floor(qrRawModules(ver) / 8) - QR_ECC_PER_BLOCK_M[ver] * QR_BLOCKS_M[ver];
}

function qrAlignPositions(ver) {
  if (ver === 1) return [];
  const n = Math.floor(ver / 7) + 2;
  const size = ver * 4 + 17;
  const step = Math.floor((ver * 8 + n * 3 + 5) / (n * 4 - 4)) * 2;
  const out = [6];
  for (let pos = size - 7; out.length < n; pos -= step) out.splice(1, 0, pos);
  return out;
}

function gfMul(x, y) {
  let z = 0;
  for (let i = 7; i >= 0; i--) {
    z = (z << 1) ^ ((z >>> 7) * 0x11d);
    z ^= ((y >>> i) & 1) * x;
  }
  return z & 0xff;
}

function rsDivisor(degree) {
  const res = new Array(degree).fill(0);
  res[degree - 1] = 1;
  let root = 1;
  for (let i = 0; i < degree; i++) {
    for (let j = 0; j < degree; j++) {
      res[j] = gfMul(res[j], root);
      if (j + 1 < degree) res[j] ^= res[j + 1];
    }
    root = gfMul(root, 0x02);
  }
  return res;
}

function rsRemainder(data, divisor) {
  const res = new Array(divisor.length).fill(0);
  for (const b of data) {
    const factor = b ^ res.shift();
    res.push(0);
    for (let i = 0; i < divisor.length; i++) res[i] ^= gfMul(divisor[i], factor);
  }
  return res;
}

function qrMaskBit(mask, x, y) {
  switch (mask) {
    case 0: return (x + y) % 2 === 0;
    case 1: return y % 2 === 0;
    case 2: return x % 3 === 0;
    case 3: return (x + y) % 3 === 0;
    case 4: return (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0;
    case 5: return ((x * y) % 2) + ((x * y) % 3) === 0;
    case 6: return (((x * y) % 2) + ((x * y) % 3)) % 2 === 0;
    default: return (((x + y) % 2) + ((x * y) % 3)) % 2 === 0;
  }
}

function qrPenalty(m) {
  const n = m.length;
  let p = 0;
  const line = (get) => {
    let run = 1;
    for (let i = 1; i < n; i++) {
      if (get(i) === get(i - 1)) run++;
      else { if (run >= 5) p += run - 2; run = 1; }
    }
    if (run >= 5) p += run - 2;
    // 1:1:3:1:1 finder-like pattern with 4 light modules on one side.
    for (let i = 0; i + 10 < n; i++) {
      const a = [];
      for (let k = 0; k < 11; k++) a.push(get(i + k) ? 1 : 0);
      const s = a.join("");
      if (s === "10111010000" || s === "00001011101") p += 40;
    }
  };
  for (let y = 0; y < n; y++) line((i) => m[y][i]);
  for (let x = 0; x < n; x++) line((i) => m[i][x]);
  let dark = 0;
  for (let y = 0; y < n; y++) {
    for (let x = 0; x < n; x++) {
      if (m[y][x]) dark++;
      if (y < n - 1 && x < n - 1) {
        const c = m[y][x];
        if (c === m[y][x + 1] && c === m[y + 1][x] && c === m[y + 1][x + 1]) p += 3;
      }
    }
  }
  p += Math.floor(Math.abs((dark * 100) / (n * n) - 50) / 5) * 10;
  return p;
}

/** Encode `text` as a QR code. opts.mask (0-7) forces a mask, opts.version a version. */
export function qrMatrix(text, opts = {}) {
  const bytes = Array.from(new TextEncoder().encode(String(text)));
  let ver = 0;
  for (let v = opts.version || 1; v <= QR_MAX_VERSION; v++) {
    const ccBits = v < 10 ? 8 : 16;
    if (4 + ccBits + bytes.length * 8 <= qrDataCodewords(v) * 8) { ver = v; break; }
  }
  if (!ver) throw new Error(tr("common.too_long_for_a_qr_code"));
  const size = ver * 4 + 17;
  const capBits = qrDataCodewords(ver) * 8;

  // ---- data bits
  const bits = [];
  const put = (val, len) => { for (let i = len - 1; i >= 0; i--) bits.push((val >>> i) & 1); };
  put(4, 4);
  put(bytes.length, ver < 10 ? 8 : 16);
  for (const b of bytes) put(b, 8);
  put(0, Math.min(4, capBits - bits.length));
  put(0, (8 - (bits.length % 8)) % 8);
  for (let pad = 0xec; bits.length < capBits; pad ^= 0xec ^ 0x11) put(pad, 8);
  const data = [];
  for (let i = 0; i < bits.length; i += 8) {
    let b = 0;
    for (let k = 0; k < 8; k++) b = (b << 1) | bits[i + k];
    data.push(b);
  }

  // ---- error correction and interleaving
  const numBlocks = QR_BLOCKS_M[ver];
  const eccLen = QR_ECC_PER_BLOCK_M[ver];
  const raw = Math.floor(qrRawModules(ver) / 8);
  const numShort = numBlocks - (raw % numBlocks);
  const shortLen = Math.floor(raw / numBlocks);
  const div = rsDivisor(eccLen);
  const blocks = [];
  for (let i = 0, k = 0; i < numBlocks; i++) {
    const dat = data.slice(k, k + shortLen - eccLen + (i < numShort ? 0 : 1));
    k += dat.length;
    const ecc = rsRemainder(dat, div);
    if (i < numShort) dat.push(0);
    blocks.push(dat.concat(ecc));
  }
  const words = [];
  for (let i = 0; i < blocks[0].length; i++) {
    for (let j = 0; j < blocks.length; j++) {
      if (i !== shortLen - eccLen || j >= numShort) words.push(blocks[j][i]);
    }
  }

  // ---- function patterns
  const mod = [];
  const fn = [];
  for (let y = 0; y < size; y++) { mod.push(new Array(size).fill(false)); fn.push(new Array(size).fill(false)); }
  const setF = (x, y, d) => { mod[y][x] = d; fn[y][x] = true; };
  for (let i = 0; i < size; i++) { setF(6, i, i % 2 === 0); setF(i, 6, i % 2 === 0); }
  const finder = (cx, cy) => {
    for (let dy = -4; dy <= 4; dy++) {
      for (let dx = -4; dx <= 4; dx++) {
        const x = cx + dx, y = cy + dy;
        if (x < 0 || y < 0 || x >= size || y >= size) continue;
        const d = Math.max(Math.abs(dx), Math.abs(dy));
        setF(x, y, d !== 2 && d !== 4);
      }
    }
  };
  finder(3, 3); finder(size - 4, 3); finder(3, size - 4);
  const al = qrAlignPositions(ver);
  const last = al.length - 1;
  for (let i = 0; i < al.length; i++) {
    for (let j = 0; j < al.length; j++) {
      if ((i === 0 && j === 0) || (i === 0 && j === last) || (i === last && j === 0)) continue;
      for (let dy = -2; dy <= 2; dy++) {
        for (let dx = -2; dx <= 2; dx++) setF(al[i] + dx, al[j] + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
      }
    }
  }
  const drawFormat = (mask) => {
    const d = (0 << 3) | mask; // level M = 00
    let rem = d;
    for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
    const b = ((d << 10) | rem) ^ 0x5412;
    const bit = (i) => ((b >>> i) & 1) === 1;
    for (let i = 0; i <= 5; i++) setF(8, i, bit(i));
    setF(8, 7, bit(6)); setF(8, 8, bit(7)); setF(7, 8, bit(8));
    for (let i = 9; i < 15; i++) setF(14 - i, 8, bit(i));
    for (let i = 0; i < 8; i++) setF(size - 1 - i, 8, bit(i));
    for (let i = 8; i < 15; i++) setF(8, size - 15 + i, bit(i));
    setF(8, size - 8, true);
  };
  drawFormat(0);
  if (ver >= 7) {
    let rem = ver;
    for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >>> 11) * 0x1f25);
    const b = (ver << 12) | rem;
    for (let i = 0; i < 18; i++) {
      const d = ((b >>> i) & 1) === 1;
      const a = size - 11 + (i % 3), c = Math.floor(i / 3);
      setF(a, c, d); setF(c, a, d);
    }
  }

  // ---- codewords, zigzag
  let bi = 0;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    for (let v = 0; v < size; v++) {
      for (let j = 0; j < 2; j++) {
        const x = right - j;
        const up = ((right + 1) & 2) === 0;
        const y = up ? size - 1 - v : v;
        if (!fn[y][x] && bi < words.length * 8) {
          mod[y][x] = ((words[bi >>> 3] >>> (7 - (bi & 7))) & 1) === 1;
          bi++;
        }
      }
    }
  }

  // ---- mask
  const applyMask = (mask) => {
    for (let y = 0; y < size; y++) {
      for (let x = 0; x < size; x++) if (!fn[y][x] && qrMaskBit(mask, x, y)) mod[y][x] = !mod[y][x];
    }
  };
  let mask = opts.mask;
  if (mask === undefined || mask === null) {
    let best = Infinity;
    for (let k = 0; k < 8; k++) {
      applyMask(k); drawFormat(k);
      const p = qrPenalty(mod);
      if (p < best) { best = p; mask = k; }
      applyMask(k); // XOR again undoes it
    }
  }
  applyMask(mask);
  drawFormat(mask);
  return { version: ver, mask, size, modules: mod };
}

const SVG_NS = "http://www.w3.org/2000/svg";

/** A QR code as an SVG element (dark on white, 4-module quiet zone). */
export function qrSvg(text, px = 260) {
  const q = qrMatrix(text);
  const quiet = 4;
  const n = q.size + quiet * 2;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${n} ${n}`);
  svg.setAttribute("width", String(px));
  svg.setAttribute("height", String(px));
  svg.setAttribute("shape-rendering", "crispEdges");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", tr("common.qr_code_of_the_share_link"));
  const bg = document.createElementNS(SVG_NS, "rect");
  bg.setAttribute("width", String(n));
  bg.setAttribute("height", String(n));
  bg.setAttribute("fill", "#ffffff");
  svg.appendChild(bg);
  let d = "";
  for (let y = 0; y < q.size; y++) {
    for (let x = 0; x < q.size; x++) {
      if (!q.modules[y][x]) continue;
      let w = 1;
      while (x + w < q.size && q.modules[y][x + w]) w++;
      d += `M${x + quiet} ${y + quiet}h${w}v1h-${w}z`;
      x += w - 1;
    }
  }
  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute("d", d);
  path.setAttribute("fill", "#000000");
  svg.appendChild(path);
  return svg;
}


/* =================================================================== helpers */
const CONTROL_DOMAINS = new Set([
  "light", "switch", "input_boolean", "fan", "siren", "lock", "cover", "valve", "climate",
  "scene", "script", "button", "input_button", "number", "input_number", "select",
  "input_select", "media_player", "alarm_control_panel",
]);
const NOTIFY_DOMAINS = new Set(["lock", "cover", "valve", "alarm_control_panel"]);
const HIDDEN_DOMAINS = new Set([
  "persistent_notification", "conversation", "tts", "stt", "wake_word", "assist_satellite",
  "ai_task", "notify", "update", "zone", "sun",
]);
/* Not something a share can wait for: an event's state is only when it last happened. */
const NOT_A_CONDITION = new Set([...HIDDEN_DOMAINS, "event"]);
/* Helpers and automations: left out of the device picker unless already shared. */
const PICKER_SKIP = new Set([
  "automation", "input_text", "input_datetime", "counter", "timer", "todo", "calendar",
  "date", "time", "datetime", "text",
]);
const DOMAIN_NAMES = lazy(() => ({
  light: tr("common.lights"), switch: tr("common.switches"), input_boolean: tr("common.toggles"), fan: tr("common.fans"), siren: tr("common.sirens"),
  lock: tr("common.locks"), cover: tr("common.blinds_doors_and_gates"), valve: tr("common.valves"), climate: tr("common.heating_and_cooling"),
  scene: tr("common.scenes"), script: tr("common.scripts"), button: tr("common.buttons"), input_button: tr("common.buttons_helpers"),
  number: tr("common.numbers"), input_number: tr("common.numbers_helpers"), select: tr("common.choices"),
  input_select: tr("common.choices_helpers"), media_player: tr("common.media_players"), sensor: tr("common.sensors"),
  binary_sensor: tr("common.sensors_on_off"), camera: tr("common.cameras"), alarm_control_panel: tr("common.alarm"), event: tr("common.doorbells_and_buttons"),
  weather: tr("common.weather"), person: tr("common.people"), device_tracker: tr("common.trackers"), vacuum: tr("common.vacuums"),
  water_heater: tr("common.water_heaters"), humidifier: tr("common.humidifiers"), automation: tr("common.automations"),
  input_text: tr("common.text_helpers"), input_datetime: tr("common.dates_and_times_helpers"), counter: tr("common.counters"),
  timer: tr("common.timers"), calendar: tr("common.calendars"), todo: tr("common.to_do_lists"), image: tr("common.images"),
  remote: tr("common.remotes"), lawn_mower: tr("common.lawn_mowers"), text: tr("common.text"), date: tr("common.dates"), time: tr("common.times"),
  datetime: tr("common.dates_and_times"),
  assist_satellite: tr("common.voice_assistants"),   // announce-seam
}));
HIDDEN_DOMAINS.delete("assist_satellite");   // announce-seam: voice satellites can take spoken messages
const DOMAIN_ORDER = [
  "light", "switch", "fan", "climate", "cover", "lock", "valve", "media_player", "scene",
  "script", "alarm_control_panel", "event", "camera", "sensor", "binary_sensor",
];
const STATUS = lazy(() => ({
  active: [tr("common.active"), "ok"], expired: [tr("common.ended"), "muted"], revoked: [tr("common.turned_off"), "muted"],
  used_up: [tr("common.used_up"), "muted"], not_yet: [tr("common.not_started"), "warn"],
}));
/* Status of a share received from another home (link.py STATUS_SAYS, plus not_loaded). */
const RECV_STATUS = lazy(() => ({
  live: [tr("common.connected"), "ok"], connecting: [tr("common.connecting"), "muted"], offline: [tr("common.cannot_reach"), "warn"],
  not_loaded: [tr("common.not_running"), "warn"], signed_out: [tr("common.signed_out"), "warn"], revoked: [tr("common.turned_off"), "muted"],
  expired: [tr("common.ended"), "muted"], used_up: [tr("common.used_up"), "muted"], not_yet: [tr("common.not_started"), "warn"],
  invalid: [tr("common.not_valid"), "warn"], wrong_home: [tr("common.stopped"), "warn"], other_old: [tr("common.needs_an_update"), "warn"],
  this_old: [tr("common.needs_an_update"), "warn"], other_home: [tr("common.taken"), "muted"], not_co_owner: [tr("common.taken"), "muted"],
  home_only: [tr("common.refused"), "warn"], new_link: [tr("common.new_link_made"), "warn"],
}));
/* What was asked for: Home Assistant accepting a command is not the device doing it (activity.py ACT_VERBS). */
const ACT_VERBS = lazy(() => ({
  turn_on: tr("common.asked_to_turn_on"), turn_off: tr("common.asked_to_turn_off"), toggle: tr("common.asked_to_switch"), lock: tr("common.asked_to_lock"),
  unlock: tr("common.asked_to_unlock"), open: tr("common.asked_to_open"), close: tr("common.asked_to_close"), stop: tr("common.asked_to_stop"),
  set_position: tr("common.asked_to_move"), set_temperature: tr("common.asked_to_set_the_temperature_of"),
  set_hvac_mode: tr("common.asked_to_change_the_mode_of"), activate: tr("common.asked_to_start"), run: tr("common.asked_to_run"),
  press: tr("common.asked_to_press"), set_value: tr("common.asked_to_change"), select: tr("common.asked_to_change"),
  play_pause: tr("common.asked_to_play_or_pause"),
}));
const REFUSED_SAY = lazy(() => ({
  view_only: tr("common.view_only"), out_of_scope: tr("common.not_part_of_this_share"), bad_action: tr("common.action_not_allowed"),
  revoked: tr("common.share_was_turned_off"), expired: tr("common.share_had_ended"), used_up: tr("common.no_opens_left"),
  not_yet: tr("common.not_open_yet"), unknown: tr("common.wrong_link"), bad_secret: tr("common.wrong_link"),
  bad_signature: tr("common.share_was_changed_outside_home_assistant"), too_many: tr("common.too_many_attempts"),
  sign_in: tr("common.not_signed_in"), bad_code: tr("common.wrong_code"), confirm: tr("common.a_wrong_code_was_typed"), signed_out: tr("common.signed_out_by_you"),
  slow_down: tr("common.too_many_requests_from_one_place"), full: tr("common.too_many_watching_at_once"),
  // announce-seam: spoken messages (announce.py): what a refusal was, the speakers' kinds of device
  quiet_hours: tr("common.quiet_hours_for_messages"), announce_wait: tr("common.messages_too_close_together"),
  announce_hour: tr("common.too_many_messages_this_hour"), announce_busy: tr("common.too_many_messages_on_this_share"),
  no_announce: tr("common.this_share_can_t_speak"), typed_only: tr("common.typed_messages_only"), audio_type: tr("common.recording_not_accepted"),
  big_audio: tr("common.recording_too_large"), long_audio: tr("common.recording_too_long"), short_audio: tr("common.recording_too_short"),
  bad_audio: tr("common.recording_could_not_be_played"), empty_text: tr("common.empty_message"), long_text: tr("common.message_too_long"),
  no_voice: tr("common.no_voice_for_typed_messages"), cant_take: tr("common.speaker_can_t_take_messages"),
}));
const SPEAKER_DOMAINS = new Set(["media_player", "assist_satellite"]);   // announce-seam
const LINK_SAY = lazy(() => (tr("common.open_on_a_phone_or_paste")));
const PEOPLE_SAY = lazy(() => (tr("common.each_person_gets_their_own_code")));
const SAME_LINK = lazy(() => (tr("common.same_link_people_already_using_it")));
const NEED_CODE = lazy(() => (tr("common.this_share_asks_for_a_code")));

const ICONS = {
  menu: "M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z",
  warn: "M13,14H11V9H13M13,18H11V16H13M1,21H23L12,2L1,21Z",
  chev: "M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z",
  close: "M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z",
};

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (k in e && typeof v !== "string") e[k] = v;
      else e.setAttribute(k, v === true ? "" : v);
    }
  }
  for (const kid of kids) {
    if (kid === null || kid === undefined || kid === false) continue;
    e.appendChild(typeof kid === "string" ? document.createTextNode(kid) : kid);
  }
  return e;
}

function icon(name, cls) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon" + (cls ? " " + cls : ""));
  svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(SVG_NS, "path");
  p.setAttribute("d", ICONS[name]);
  svg.appendChild(p);
  return svg;
}

/** Set text only when it differs, so live updates do not churn the DOM. */
function setText(node, t) {
  const v = t === undefined || t === null ? "" : String(t);
  if (node.textContent !== v) node.textContent = v;
}

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const domainOf = (eid) => String(eid).split(".", 1)[0];
const parseTime = (s) => (s ? new Date(s) : null);
/* ---------------------------------------------------------------- errors
 * Everything the panel catches goes through errText before it is put on screen. What can
 * arrive: a string; an Error; Home Assistant's websocket error {code, message}; the
 * frontend's own reply when the connection drops, {type: "result", error: {code: 3,
 * message: "Connection lost"}}, or that code bare; a message that is not a string; an
 * Event (a websocket or connection error). It never answers "[object Object]": what it
 * can't read becomes ERR_FALLBACK, and the raw error goes to the browser console. */
const ERR_FALLBACK = lazy(() => (tr("common.something_went_wrong_details_are_in")));
const ERR_LOST = lazy(() => (tr("common.lost_the_connection_to_home_assistant")));
// home-assistant-js-websocket's own codes (numbers; Home Assistant's are words)
const HAWS_CODES = lazy(() => ({ 1: ERR_LOST(), 2: tr("common.home_assistant_no_longer_accepts_this"), 3: ERR_LOST() }));
const readable = (t) => {
  if (typeof t !== "string") return "";
  const s = t.trim();
  return s && !/\[object [A-Za-z]*\]/.test(s) ? s : "";
};
const isEvent = (e) => (typeof Event !== "undefined" && e instanceof Event)
  || (typeof e.type === "string" && typeof e.timeStamp === "number" && "target" in e);
function errPlain(e, depth) {
  if (e === null || e === undefined || depth > 4) return "";
  if (typeof e === "string") return readable(e);
  if (typeof e === "number") return depth === 0 || depth === 1 ? HAWS_CODES()[e] || "" : "";
  if (typeof e !== "object") return "";
  if (isEvent(e)) return ERR_LOST();
  if (typeof e.code === "number" && HAWS_CODES()[e.code]) return HAWS_CODES()[e.code];
  const m = typeof e.message === "number" ? "" : errPlain(e.message, depth + 1);
  if (m) return m;
  const inner = e.error !== e ? errPlain(e.error, depth + 1) : "";
  if (inner) return inner;
  return readable(e.code);        // a code with no words, as Home Assistant sent it
}
export function errText(e) {
  let t = "";
  try { t = errPlain(e, 0); } catch (_) { /* a getter that throws: unreadable */ }
  if (t) return t;
  try { console.error("Xenia:", e); } catch (_) { /* no console */ }
  return ERR_FALLBACK();
}
globalThis.__xeniaErrText = errText;   // for push_panel.js, loaded on demand
/** The raw error, for the Home Assistant log: never shown on screen. */
function errDetail(e) {
  try {
    if (e === null || e === undefined) return String(e);
    if (typeof e !== "object") return `${typeof e}: ${String(e)}`.slice(0, 1000);
    if (isEvent(e)) return `Event ${e.type}${e.code !== undefined ? ` code ${e.code}` : ""}${e.reason ? ` ${e.reason}` : ""}`;
    if (e instanceof Error) return `${e.name}: ${e.message}${e.stack ? `\n${String(e.stack).split("\n").slice(1, 4).join("\n")}` : ""}`.slice(0, 1000);
    return JSON.stringify(e).slice(0, 1000);
  } catch (_) {
    return "(could not be written out)";
  }
}
const REFRESH_FAIL = lazy(() => (tr("common.could_not_load_your_shares")));
const RECV_FAIL = lazy(() => (tr("common.could_not_read_what_was_shared")));
const lowerFirst = (t) => (t ? t.charAt(0).toLowerCase() + t.slice(1) : t);
/** People on a share who have not been removed. */
const activePeople = (s) => ((s && s.people) || []).filter((p) => !p.removed);
const accessOf = (a) => (a === "control" || a === "watch" || a === "talk" || a === "announce" ? a : "view");   // intercom-seam: watch, talk; announce-seam: announce
const HISTORY_CHOICES = lazy(() => ([["none", tr("common.none")], [1, tr("common.last_hour")], [24, tr("common.last_24_hours")], [168, tr("common.last_7_days")],
  [720, tr("common.last_30_days")], ["period", tr("common.a_set_period")]]));
/** Seconds since 1970 -> the value a datetime-local input shows, in local time. */
function toLocalInput(t) {
  if (!t) return "";
  const d = new Date(t * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
/** A share's history setting in words, or "" for none. */
function historyText(h) {
  if (!h) return "";
  if (h.hours) {
    const c = HISTORY_CHOICES().find(([v]) => v === h.hours);
    return c ? c[1] : tr("common.last_hours_hours", { hours: h.hours });
  }
  if (h.from && h.to) {
    const f = (t) => new Date(t * 1000).toLocaleString(I18N.locale, { dateStyle: "medium", timeStyle: "short" });
    return tr("common.f_to_f2", { from: f(h.from), to: f(h.to) });
  }
  return "";
}
const histSig = (h) => JSON.stringify(h && Object.keys(h).length ? [h.hours || 0, h.from || 0, h.to || 0] : null);

/* ------------------------------------------------ limits on a share
 * The same rules as the server (grant.py: CLAMP_KEYS, ACTIONS, clean_windows,
 * check_scoping), so the form only offers what will be accepted. Whatever the
 * server still refuses is shown in its own words. */
const CLAMP_LABELS = lazy(() => ({
  temperature: tr("common.temperature"), target_temp_low: tr("common.lowest_of_a_range"), target_temp_high: tr("common.highest_of_a_range"),
  humidity: tr("common.humidity"), brightness_pct: tr("common.brightness"), percentage: tr("common.speed"), position: tr("common.position"),
  value: tr("common.value"), volume_level: tr("common.volume_0_1"),
}));
const CODE_DOMAINS = new Set(["lock", "alarm_control_panel"]);
const DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const DAY_SHORT = lazy(() => ({ mon: tr("common.mon"), tue: tr("common.tue"), wed: tr("common.wed"), thu: tr("common.thu"), fri: tr("common.fri"), sat: tr("common.sat"), sun: tr("common.sun") }));
const MAX_WINDOWS = 14;
const MAX_CREDS = 4;
const SCOPES = lazy(() => ([["", tr("common.devices")], ["presence", tr("common.presence_only")], ["stats", tr("common.summaries_only")]]));
const SCOPE_DOMAINS = { presence: new Set(["person", "device_tracker"]), stats: new Set(["sensor"]) };
const STATS_CHOICES = lazy(() => ([[24, tr("common.last_24_hours")], [168, tr("common.last_7_days")]]));
const WIFI_SECURITY = lazy(() => ([["WPA", tr("common.wpa_wpa2_wpa3")], ["WEP", "WEP"], ["nopass", tr("common.none_open_network")]]));
const CO_SAY = lazy(() => (tr("common.two_owners_of_these_devices_that")));
const CO_WHY = lazy(() => (tr("common.not_with_a_co_owner_home")));
// The same as the server's clean_authority (grant.py).
const AUTHORITY_RE = /^(?:scifx:\/\/)?([a-z2-7]{32})(?:\/.*)?$/;
const cleanAuthority = (t) => { const m = AUTHORITY_RE.exec(String(t || "").trim().toLowerCase()); return m ? m[1] : null; };
const STATE_HINTS = {
  binary_sensor: ["on", "off"], input_boolean: ["on", "off"], switch: ["on", "off"], light: ["on", "off"],
  lock: ["locked", "unlocked"], cover: ["open", "closed"], valve: ["open", "closed"],
  person: ["home", "not_home"], device_tracker: ["home", "not_home"],
  alarm_control_panel: ["disarmed", "armed_home", "armed_away", "armed_night", "triggered"],
};
const numOr = (v, d) => (v === null || v === undefined || v === "" || !Number.isFinite(Number(v)) ? d : Number(v));
const fmtNum = (n) => String(Math.round(Number(n) * 1000) / 1000);
const clampSig = (c) => JSON.stringify(Object.keys(c || {}).sort().map((k) => [k, (c[k] || []).map(Number)]));
const entSig = (list) => JSON.stringify(list.map((e) => [e.entity_id, accessOf(e.access), clampSig(e.clamp), !!e.confirm]).sort());
const winSig = (ws) => JSON.stringify((ws || []).map((w) => [DAY_KEYS.filter((d) => w.days.includes(d)), w.from, w.to]));
const copyWins = (ws) => (ws || []).map((w) => ({ days: [...(w.days || [])], from: w.from || "", to: w.to || "" }));

/** What a limit on this device can narrow: [{key, label, lo, hi, step}] within the device's own range. */
function clampSpecs(eid, st, tempUnit) {
  const d = domainOf(eid);
  const a = (st && st.attributes) || {};
  const sf = Number(a.supported_features) || 0;
  const out = [];
  const add = (key, lo, hi, step, label) => out.push({ key, lo, hi, step: step || "any", label: label || CLAMP_LABELS()[key] });
  const u = tempUnit ? ` (${tempUnit})` : "";
  if (d === "climate") {
    const lo = numOr(a.min_temp, 7), hi = numOr(a.max_temp, 35), step = numOr(a.target_temp_step, "any");
    if ((sf & 1) || a.temperature !== undefined) add("temperature", lo, hi, step, tr("common.temperature") + u);
    if ((sf & 2) || a.target_temp_low !== undefined) {
      add("target_temp_low", lo, hi, step, tr("common.lowest_of_a_range") + u);
      add("target_temp_high", lo, hi, step, tr("common.highest_of_a_range") + u);
    }
    if ((sf & 4) || a.humidity !== undefined) add("humidity", numOr(a.min_humidity, 30), numOr(a.max_humidity, 99), 1);
  } else if (d === "water_heater") {
    add("temperature", numOr(a.min_temp, 30), numOr(a.max_temp, 60), numOr(a.target_temp_step, "any"), tr("common.temperature") + u);
  } else if (d === "humidifier") {
    add("humidity", numOr(a.min_humidity, 0), numOr(a.max_humidity, 100), 1);
  } else if (d === "light") {
    const modes = Array.isArray(a.supported_color_modes) ? a.supported_color_modes : [];
    if (modes.some((m) => m !== "onoff")) add("brightness_pct", 1, 100, 1);
  } else if (d === "fan") {
    if ((sf & 1) || a.percentage !== undefined) add("percentage", 0, 100, numOr(a.percentage_step, 1));
  } else if (d === "cover" || d === "valve") {
    if ((sf & 4) || a.current_position !== undefined) add("position", 0, 100, 1);
  } else if (d === "number" || d === "input_number") {
    add("value", numOr(a.min, 0), numOr(a.max, 100), numOr(a.step, "any"));
  } else if (d === "media_player") {
    if (sf & 4) add("volume_level", 0, 1, 0.01);
  }
  return out;
}

/** A recovery kit's check word from the file's bytes: the server's check_word (sha256, base32, 6 letters). */
async function kitCheck(bytes) {
  if (!(window.crypto && crypto.subtle)) return null;     // not a secure context: type the word instead
  const h = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const A = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let out = "", val = 0, bits = 0;
  for (const b of h) {
    val = ((val << 8) | b) & 0xffff;
    bits += 8;
    while (bits >= 5) { out += A[(val >>> (bits - 5)) & 31]; bits -= 5; }
    if (out.length >= 6) break;
  }
  return out.slice(0, 6).toLowerCase();
}

function daysText(days) {
  const set = DAY_KEYS.filter((d) => (days || []).includes(d));
  if (set.length === 7) return tr("common.every_day");
  if (set.join() === "mon,tue,wed,thu,fri") return tr("common.weekdays");
  if (set.join() === "sat,sun") return tr("common.weekends");
  return set.map((d) => DAY_SHORT()[d]).join(" ");
}

/** A person's time windows in words. */
function winText(ws) {
  if (!ws || !ws.length) return tr("common.any_time");
  return ws.map((w) => `${daysText(w.days)} ${w.from || "?"}–${w.to || "?"}`).join("; ");
}

/** The first thing wrong with a list of windows, or "". */
function winProblem(ws) {
  if (ws.length > MAX_WINDOWS) return tr("common.up_to_max_windows_times_per_person", { max: MAX_WINDOWS });
  for (const w of ws) {
    if (!w.days.length) return tr("common.pick_at_least_one_day_for");
    if (!/^\d\d:\d\d$/.test(w.from || "") || !/^\d\d:\d\d$/.test(w.to || "")) return tr("common.give_each_time_a_start_and");
    if (w.from === w.to) return tr("common.a_time_has_to_end_at");
  }
  return "";
}
const limSig = (lim) => JSON.stringify(Object.keys(lim).sort().map((k) => [k, lim[k]]));
// The same as the server's PUBLIC_LIMITS (grant.py).
const PUBLIC_LIMITS = { every: 30, watchers: 50, per_minute: 20, quiet: true };
const EVERY_CHOICES = lazy(() => ([[0, tr("common.live")], [5, tr("common.every_5_s")], [30, tr("common.every_30_s")], [60, tr("common.every_minute")], [300, tr("common.every_5_minutes")]]));
const EVERY_SAY = lazy(() => ({ 5: tr("common.every_5_s_2"), 30: tr("common.every_30_s_2"), 60: tr("common.every_minute_2"), 300: tr("common.every_5_minutes_2") }));

function sameDay(a, b) {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

function fmtClock(d) {
  return d.toLocaleTimeString(I18N.locale, { hour: "2-digit", minute: "2-digit" });
}

/** "19:05" today, "yesterday 19:05", "Tue 14 Oct, 06:00" otherwise. */
function fmtWhen(d) {
  if (!d) return "";
  const now = new Date();
  if (sameDay(d, now)) return fmtClock(d);
  const y = new Date(now); y.setDate(now.getDate() - 1);
  if (sameDay(d, y)) return tr("common.yesterday_time", { time: fmtClock(d) });
  const t = new Date(now); t.setDate(now.getDate() + 1);
  if (sameDay(d, t)) return tr("common.tomorrow_time", { time: fmtClock(d) });
  const opts = { weekday: "short", day: "numeric", month: "short" };
  if (d.getFullYear() !== now.getFullYear()) opts.year = "numeric";
  return d.toLocaleDateString(I18N.locale, opts) + ", " + fmtClock(d);
}

/** fmtWhen without a closing period ("p.m."), for use inside a sentence. */
const whenIn = (d) => fmtWhen(d).replace(/\.$/, "");

function fmtLeft(ms) {
  const min = Math.max(1, Math.round(ms / 60000));
  if (min < 60) return tr("common.n_minutes", { n: min });
  const h = Math.floor(min / 60), m = min % 60;
  if (h < 24) return m && h < 6 ? tr("common.h_h_m_min", { h: h, m: m }) : tr("common.n_hours", { n: h });
  const days = Math.round(h / 24);
  return tr("common.n_days", { n: days });
}

/** Hours from now until the next 06:00 that is at least an hour away. */
function hoursUntilMorning() {
  const now = new Date();
  const t = new Date(now);
  t.setHours(6, 0, 0, 0);
  if (t.getTime() - now.getTime() < 3600000) t.setDate(t.getDate() + 1);
  return (t.getTime() - now.getTime()) / 3600000;
}

/** "2 h ago", for the last open from outside. */
function agoText(d) {
  const ms = Date.now() - d.getTime();
  if (ms < 90 * 1000) return tr("common.just_now");
  if (ms < 60 * 60 * 1000) return tr("common.round_min_ago", { ms: Math.round(ms / 60000) });
  if (ms < 36 * 3600 * 1000) return tr("common.round_h_ago", { ms: Math.round(ms / 3600000) });
  return `${Math.round(ms / 86400000)} days ago`;
}

function durText(p) {
  if (p.no_end) return tr("common.no_end");
  const h = Number(p.hours || 0);
  if (h >= 48 && h % 24 === 0) return `${h / 24} days`;
  if (h >= 1) return `${Math.round(h * 10) / 10} ${h === 1 ? "hour" : "hours"}`;
  return tr("common.round_min", { m: Math.round(h * 60) });
}

function friendly(hass, eid) {
  const s = hass && hass.states && hass.states[eid];
  return (s && s.attributes && s.attributes.friendly_name) || eid;
}

function stateText(s) {
  if (!s) return "";
  const v = s.state;
  if (v === "on") return tr("common.on");
  if (v === "off") return tr("common.off");
  if (v === "unavailable") return tr("common.unavailable");
  if (v === "unknown") return tr("common.unknown");
  const unit = s.attributes && s.attributes.unit_of_measurement;
  if (unit) return `${v} ${unit}`;
  // A scene, script button or input_datetime holds a timestamp: say it like a person would
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(String(v))) {
    const d = new Date(v);
    if (!Number.isNaN(d.getTime())) return tr("common.last_used_when", { when: fmtWhen(d).replace(/\.$/, "") });
  }
  const t = String(v).replace(/_/g, " ");
  return t.charAt(0).toUpperCase() + t.slice(1);
}

function domainTitle(d) {
  return DOMAIN_NAMES()[d] || d.charAt(0).toUpperCase() + d.slice(1).replace(/_/g, " ");
}

/** Entity ids named in a list of card configs (entity, entities: [id | {entity}]). */
/** A small line chart of [time, value] points between t0 and t1. */
function spark(points, t0, t1) {
  const W = 300, H = 48;
  const vs = points.map((p) => p[1]);
  const lo = Math.min(...vs), hi = Math.max(...vs);
  const x = (t) => ((t - t0) / Math.max(1, t1 - t0)) * W;
  const y = (v) => (hi === lo ? H / 2 : H - 4 - ((v - lo) / (hi - lo)) * (H - 8));
  let d = "";
  points.forEach(([t, v], i) => {
    const px = Math.max(0, x(t)).toFixed(1);
    if (i) d += ` H${px}`;          // a state holds until the next change
    d += `${i ? " V" : "M" + px + " "}${y(v).toFixed(1)}`;
  });
  d += ` H${W}`;
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("class", "spark");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", tr("common.history_chart"));
  const path = document.createElementNS(NS, "path");
  path.setAttribute("d", d);
  svg.appendChild(path);
  return svg;
}

/** The cards of a dashboard view, in order, whatever its layout. */
function viewCards(view) {
  if (!view || typeof view !== "object") return [];
  const out = [...(Array.isArray(view.cards) ? view.cards : [])];
  for (const sec of Array.isArray(view.sections) ? view.sections : []) {
    for (const c of Array.isArray(sec && sec.cards) ? sec.cards : []) out.push(c);
  }
  return out;
}

function cardEntityIds(cards) {
  const out = [];
  const add = (x) => {
    const id = typeof x === "string" ? x : (x && typeof x.entity === "string" ? x.entity : null);
    if (id && !out.includes(id)) out.push(id);
  };
  for (const c of cards || []) {
    if (!c || typeof c !== "object") continue;
    add(c.entity);
    for (const x of Array.isArray(c.entities) ? c.entities : []) add(x);
  }
  return out;
}

async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_e) { /* fall through to the old way */ }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.cssText = "position:fixed;top:0;left:0;opacity:0;pointer-events:none";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (_e) { ok = false; }
  ta.remove();
  return ok;
}

const STYLE = `
:host {
  --p-primary: var(--primary-color, #03a9f4);
  --p-text: var(--primary-text-color, #212121);
  --p-text2: var(--secondary-text-color, #5f6368);
  --p-card: var(--card-background-color, #ffffff);
  --p-bg: var(--primary-background-color, #f5f6f8);
  --p-line: var(--divider-color, rgba(0,0,0,.12));
  --p-err: var(--error-color, #db4437);
  --p-ok: var(--success-color, #2e7d32);
  --p-warn: var(--warning-color, #c77700);
  --p-on-primary: var(--text-primary-color, #ffffff);
  display: block;
  min-height: 100%;
  background: var(--p-bg);
  color: var(--p-text);
  font-family: var(--paper-font-body1_-_font-family, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif);
  font-size: 15px;
  line-height: 1.45;
  -webkit-font-smoothing: antialiased;
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
.icon { width: 20px; height: 20px; fill: currentColor; flex: none; }
.top {
  position: sticky; top: 0; z-index: 3;
  display: flex; align-items: center; gap: 8px;
  height: 56px; padding: 0 12px 0 16px;
  background: var(--app-header-background-color, var(--p-primary));
  color: var(--app-header-text-color, var(--p-on-primary));
}
.top h1 { font-size: 20px; font-weight: 400; margin: 0; flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.top .home { font-size: 14px; opacity: .85; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 40%; }
.menu { background: none; border: 0; color: inherit; padding: 8px; margin-left: -8px; border-radius: 50%; cursor: pointer; display: flex; }
.menu:hover { background: rgba(255,255,255,.12); }
.tabs { display: flex; gap: 4px; background: var(--p-card); border-bottom: 1px solid var(--p-line); padding: 0 12px; position: sticky; top: 56px; z-index: 2; overflow-x: auto; }
.tab { background: none; border: 0; border-bottom: 3px solid transparent; padding: 14px 14px 11px; color: var(--p-text2); font: inherit; font-weight: 500; cursor: pointer; white-space: nowrap; }
.tab[aria-selected="true"] { color: var(--p-primary); border-bottom-color: var(--p-primary); }
.narrow .tabs { padding: 0; }
.narrow .tab { flex: 1; padding: 12px 6px 9px; font-size: 14px; }
main { max-width: 920px; margin: 0 auto; padding: 20px 16px 64px; }
.narrow main { padding: 12px 12px 64px; }
.banner { display: flex; gap: 10px; align-items: flex-start; padding: 12px 14px; border-radius: 10px; margin-bottom: 14px; background: color-mix(in srgb, var(--p-err) 12%, var(--p-card)); border: 1px solid color-mix(in srgb, var(--p-err) 45%, transparent); color: var(--p-text); }
.banner .msg { flex: 1; word-break: break-word; }
.banner .x { background: none; border: 0; color: var(--p-text2); cursor: pointer; padding: 2px; display: flex; }
.note { padding: 12px 14px; border-radius: 10px; margin-bottom: 14px; display: flex; gap: 10px; align-items: flex-start; background: color-mix(in srgb, var(--p-warn) 12%, var(--p-card)); border: 1px solid color-mix(in srgb, var(--p-warn) 45%, transparent); }
.note .icon { color: var(--p-warn); margin-top: 1px; }
.card { background: var(--p-card); border-radius: 12px; border: 1px solid var(--p-line); padding: 16px; margin-bottom: 12px; box-shadow: var(--ha-card-box-shadow, none); }
.card h2, .card h3 { margin: 0; }
h2.sect { font-size: 17px; font-weight: 600; margin: 4px 0 10px; }
.share-head { display: flex; align-items: center; gap: 10px; }
.share-head .label { font-size: 17px; font-weight: 600; flex: 1; min-width: 0; overflow-wrap: anywhere; }
.rowbtn { display: flex; align-items: center; gap: 10px; width: 100%; background: none; border: 0; padding: 0; margin: 0;
  font: inherit; color: inherit; text-align: left; cursor: pointer; }
.rowbtn:focus-visible { outline: 2px solid var(--p-primary); outline-offset: 4px; border-radius: 6px; }
.rowbtn .chev { color: var(--p-text2); transition: transform .15s; }
.rowbtn[aria-expanded="true"] .chev { transform: rotate(90deg); }
.rowbtn .sum { flex: 2; min-width: 0; color: var(--p-text2); font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rowbtn .flag { color: var(--p-warn); display: flex; }
.card.compact { padding: 10px 14px; margin-bottom: 8px; }
.card.compact .share-head .label { font-size: 15px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: 0 0 30%; }
.card.compact:hover { border-color: color-mix(in srgb, var(--p-primary) 40%, var(--p-line)); }
.group { margin: 18px 0 10px; }
.rowbtn .sect { font-size: 17px; font-weight: 600; white-space: nowrap; }
.more { margin: 4px 0 14px; }
@media (max-width: 600px) {
  .rowbtn { flex-wrap: wrap; row-gap: 2px; }
  .rowbtn .sum { order: 5; flex-basis: 100%; padding-left: 30px; }
  .card.compact .share-head .label { flex: 1; }
}
.pill { font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px; white-space: nowrap; }
.pill.ok { background: color-mix(in srgb, var(--p-ok) 16%, transparent); color: var(--p-ok); }
.pill.muted { background: color-mix(in srgb, var(--p-text2) 14%, transparent); color: var(--p-text2); }
.pill.warn { background: color-mix(in srgb, var(--p-warn) 18%, transparent); color: var(--p-warn); }
.facts { display: grid; grid-template-columns: auto 1fr; gap: 4px 14px; margin: 12px 0 4px; font-size: 14px; }
.facts dt { color: var(--p-text2); }
.facts dd { margin: 0; overflow-wrap: anywhere; }
.narrow .facts { grid-template-columns: 1fr; gap: 0; }
.narrow .facts dt { margin-top: 6px; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
button.btn { font: inherit; font-size: 14px; font-weight: 500; border-radius: 8px; padding: 8px 14px; cursor: pointer; border: 1px solid var(--p-line); background: transparent; color: var(--p-primary); min-height: 38px; }
button.btn:hover { background: color-mix(in srgb, var(--p-primary) 8%, transparent); }
button.btn.primary { background: var(--p-primary); color: var(--p-on-primary); border-color: var(--p-primary); }
button.btn.primary:hover { filter: brightness(1.06); }
button.btn.danger { color: var(--p-err); }
button.btn.danger.solid { background: var(--p-err); color: #fff; border-color: var(--p-err); }
button.btn:disabled { opacity: .5; cursor: default; }
button:focus-visible, input:focus-visible, select:focus-visible, .chip:focus-visible { outline: 2px solid var(--p-primary); outline-offset: 2px; }
.warnline { display: flex; gap: 8px; align-items: flex-start; color: var(--p-err); font-size: 14px; margin-top: 10px; }
.ledger { margin-top: 12px; border-top: 1px solid var(--p-line); padding-top: 10px; font-size: 14px; }
.ledger ul { list-style: none; margin: 0; padding: 0; }
.ledger li { padding: 5px 0; border-bottom: 1px dashed var(--p-line); overflow-wrap: anywhere; }
.ledger li:last-child { border-bottom: 0; }
.ledger .t { color: var(--p-text2); }
.ledger li.bad { color: var(--p-err); }
.muted { color: var(--p-text2); }
.small { font-size: 13px; }
.empty { text-align: center; padding: 36px 16px; }
.empty p { margin: 0 0 14px; color: var(--p-text2); }
label.field { display: block; font-size: 14px; font-weight: 500; margin: 14px 0 6px; }
input[type=text], input[type=number], input[type=search], input[type=url], select {
  font: inherit; width: 100%; padding: 10px 12px; border-radius: 8px;
  border: 1px solid var(--p-line); background: var(--p-bg); color: var(--p-text); min-height: 42px;
}
input::placeholder { color: var(--p-text2); opacity: .8; }
.step { font-size: 13px; font-weight: 700; color: var(--p-primary); text-transform: uppercase; letter-spacing: .05em; margin: 0 0 8px; }
.seg { display: inline-flex; border: 1px solid var(--p-line); border-radius: 999px; overflow: hidden; flex: none; }
.seg button { font: inherit; font-size: 13px; border: 0; background: transparent; color: var(--p-text2); padding: 6px 12px; cursor: pointer; white-space: nowrap; }
.seg button[aria-pressed="true"] { background: var(--p-primary); color: var(--p-on-primary); }
.seg.big button { font-size: 14px; padding: 8px 16px; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; }
.chip { font: inherit; font-size: 14px; padding: 7px 14px; border-radius: 999px; border: 1px solid var(--p-line); background: transparent; color: var(--p-text); cursor: pointer; }
.chip[aria-pressed="true"] { background: var(--p-primary); color: var(--p-on-primary); border-color: var(--p-primary); }
.row2 { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.row2 > * { flex: 1; min-width: 180px; }
.picker { margin-top: 10px; border: 1px solid var(--p-line); border-radius: 10px; max-height: 460px; overflow-y: auto; background: var(--p-card); }
.group-h { position: sticky; top: 0; background: var(--p-bg); font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; color: var(--p-text2); padding: 6px 12px; border-bottom: 1px solid var(--p-line); z-index: 1; }
.erow { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; padding: 8px 12px; border-bottom: 1px solid var(--p-line); }
.erow:last-child { border-bottom: 0; }
.erow label.pick { display: flex; align-items: center; gap: 10px; flex: 1 1 0; min-width: 0; cursor: pointer; }
.erow input[type=checkbox] { width: 18px; height: 18px; accent-color: var(--p-primary); flex: none; margin: 0; }
.erow .nm { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.erow .id { display: block; font-size: 12px; color: var(--p-text2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.erow .txt { min-width: 0; flex: 1; }
.erow .st { font-size: 13px; color: var(--p-text2); white-space: nowrap; max-width: 30%; overflow: hidden; text-overflow: ellipsis; }
.erow .side { display: flex; align-items: center; gap: 6px; flex: none; }
.erow .viewonly { font-size: 12px; color: var(--p-text2); padding: 0 4px; white-space: nowrap; }
.erow .wi { color: var(--p-warn); display: flex; }
.erow.missing { opacity: .55; }

.narrow .erow .side { width: 100%; justify-content: flex-end; }
.narrow .erow .st { display: none; }
.notify { flex-basis: 100%; font-size: 12px; color: var(--p-warn); padding-left: 28px; }
.vcard { border: 1px solid var(--p-line); border-radius: 10px; margin-top: 10px; overflow: hidden; background: var(--p-card); }
.vcard .vh { padding: 8px 12px; font-weight: 600; font-size: 14px; background: var(--p-bg); border-bottom: 1px solid var(--p-line); }
.vhead { font-weight: 700; margin: 16px 0 0; font-size: 15px; }
.count { font-size: 14px; color: var(--p-text2); margin-top: 8px; }
.footer { display: flex; align-items: center; gap: 12px; margin-top: 18px; flex-wrap: wrap; }
.result .link { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 15px; padding: 14px; border-radius: 10px; background: var(--p-bg); border: 1px solid var(--p-line); word-break: break-all; user-select: all; margin: 12px 0; }
.result .ok { color: var(--p-ok); font-weight: 600; font-size: 18px; margin: 0 0 6px; }
.result .say { margin: 10px 0 0; }
.links .lrow { display: flex; align-items: center; gap: 12px; }
.links .lrow .txt { flex: 1; min-width: 0; }
.links .lrow b { display: block; overflow-wrap: anywhere; }
.success { color: var(--p-ok); font-weight: 500; margin-top: 10px; }
.failure { color: var(--p-err); margin-top: 10px; }
.overlay { position: fixed; inset: 0; background: rgba(0,0,0,.5); display: flex; align-items: center; justify-content: center; z-index: 10; padding: 16px; }
.dialog { background: var(--p-card); color: var(--p-text); border-radius: 16px; padding: 20px; max-width: 420px; width: 100%; max-height: calc(100vh - 32px); overflow-y: auto; box-shadow: 0 10px 40px rgba(0,0,0,.35); }
.dialog h3 { margin: 0 0 8px; font-size: 18px; }
.dialog .qr { display: flex; justify-content: center; margin: 12px 0; }
.dialog .qr svg { width: min(300px, 76vw); height: auto; border-radius: 8px; }
.dialog .linktxt { font-size: 12px; color: var(--p-text2); word-break: break-all; text-align: center; }
.dialog .actions { justify-content: flex-end; }
.toast { position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%); background: #323232; color: #fff; padding: 10px 18px; border-radius: 8px; font-size: 14px; z-index: 11; box-shadow: 0 4px 16px rgba(0,0,0,.3); }
.spin { color: var(--p-text2); padding: 16px 0; }
.check { display: flex; align-items: center; gap: 10px; font-weight: 500; cursor: pointer; margin: 2px 0 6px; }
.check input { width: 18px; height: 18px; accent-color: var(--p-primary); margin: 0; flex: none; }
.plist { list-style: none; margin: 8px 0 0; padding: 0; }
.plist li { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; padding: 8px 0; border-bottom: 1px dashed var(--p-line); }
.plist li:last-child { border-bottom: 0; }
.plist .who { flex: 1 1 180px; min-width: 0; }
.plist .who b { display: block; overflow-wrap: anywhere; }
.code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 15px; letter-spacing: .06em; color: var(--p-text); }
.addrow { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; align-items: center; }
.addrow input { flex: 1 1 160px; width: auto; }
.confirm { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.rcards { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 8px; margin-top: 12px; }
.rcard { min-width: 0; }
.rcard.full { grid-column: 1 / -1; }
.rhist { margin-top: 12px; display: grid; gap: 12px; }
.warnbox { margin-top: 12px; padding: 8px 12px; border-left: 4px solid var(--warning-color, #ff9800);
  background: rgba(255, 152, 0, .08); border-radius: 4px; }
.warnbox p { margin: 4px 0 0; }
.hrow .nm { font-weight: 500; margin-bottom: 4px; }
.spark { width: 100%; height: 48px; display: block; }
.spark path { fill: none; stroke: var(--primary-color, #03a9f4); stroke-width: 2; vector-effect: non-scaling-stroke; }
.hlist { margin: 0; padding-left: 18px; }
input[type=time], input[type=password] {
  font: inherit; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--p-line);
  background: var(--p-bg); color: var(--p-text); min-height: 40px;
}
input[type=password] { width: 100%; }
input[type=file] { font: inherit; font-size: 14px; color: var(--p-text); display: block; max-width: 100%; }
.disc { font: inherit; font-size: 12px; border: 1px dashed var(--p-line); border-radius: 999px; background: transparent; color: var(--p-primary); padding: 4px 10px; cursor: pointer; white-space: nowrap; max-width: 260px; overflow: hidden; text-overflow: ellipsis; }
.disc[aria-expanded="true"] { border-style: solid; border-color: var(--p-primary); }
.limbox { flex-basis: 100%; margin: 6px 0 2px 28px; padding: 6px 12px 8px; border-left: 3px solid var(--p-primary); background: var(--p-bg); border-radius: 6px; }
.narrow .limbox { margin-left: 0; }
.limbox p { margin: 4px 0; }
.limrow { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; margin: 6px 0; }
.limrow .limlbl { flex: 1 1 150px; font-size: 14px; }
.limrow input[type=number] { width: 92px; flex: none; min-height: 36px; padding: 6px 8px; }
.wins { flex-basis: 100%; padding: 4px 0 2px; }
.win { padding: 8px 0; border-bottom: 1px dashed var(--p-line); }
.win .addrow { margin-top: 6px; }
.win .addrow input[type=time] { flex: 0 1 130px; width: auto; }
.chips.days { gap: 4px; }
.chip.day { padding: 4px 9px; font-size: 13px; }
.morehead { justify-content: space-between; }
.morehead > * { flex: 0 1 auto; min-width: 0; }
.sub { margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--p-line); }
.sub h3 { font-size: 15px; font-weight: 600; margin: 0 0 4px; }
.credrow { display: grid; grid-template-columns: 1fr 190px 1fr auto; gap: 8px; align-items: center; margin-top: 8px; }
.narrow .credrow { grid-template-columns: 1fr; }
/* Activity */
.ahead { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin: 4px 0 12px; }
.ahead h2 { margin: 0; flex: 1 1 auto; }
.pill.err { background: color-mix(in srgb, var(--p-err) 16%, transparent); color: var(--p-err); }
.top button.reach { background: rgba(255,255,255,.92); max-width: 46%; overflow: hidden; text-overflow: ellipsis; }
.narrow .top button.reach { max-width: 40%; }
.reachnote.bad { background: color-mix(in srgb, var(--p-err) 10%, var(--p-card)); border-color: color-mix(in srgb, var(--p-err) 45%, transparent); }
.reachnote.bad .icon { color: var(--p-err); }
.ways { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.preset { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; padding: 10px 0; border-bottom: 1px dashed var(--p-line); }
.preset:last-child { border-bottom: 0; }
.preset .txt { flex: 1 1 200px; min-width: 0; }
.preset .txt b { display: block; overflow-wrap: anywhere; }
.preset .use { flex: 1 1 100%; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.preset .use input { flex: 1 1 180px; width: auto; }
button.pill { border: 0; font: inherit; font-size: 12px; font-weight: 600; cursor: pointer; }
.att h3 { font-size: 15px; font-weight: 600; margin: 0 0 2px; }
.att ul { list-style: none; margin: 8px 0 0; padding: 0; }
.att li { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; padding: 8px 0; border-top: 1px dashed var(--p-line); }
.att li .txt { flex: 1 1 220px; min-width: 0; overflow-wrap: anywhere; }
.att li .btn { min-height: 32px; padding: 4px 10px; font-size: 13px; }
.att li .btns { display: flex; gap: 6px; flex: none; }
.afilt .chips { margin-bottom: 10px; }
.afilt .chip { font-size: 13px; padding: 5px 12px; }
.afilt .grid { display: grid; grid-template-columns: 1fr 1fr 1fr 1fr; gap: 8px 10px; }
.afilt .grid label { font-size: 13px; color: var(--p-text2); display: block; }
.afilt .grid label > * { margin-top: 4px; }
.afilt input[type=date] { font: inherit; width: 100%; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--p-line); background: var(--p-bg); color: var(--p-text); min-height: 42px; }
.afilt .srch { display: flex; gap: 8px; margin-top: 10px; align-items: center; }
.afilt .srch input { flex: 1; }
.narrow .afilt .grid { grid-template-columns: 1fr 1fr; }
.aday { font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; color: var(--p-text2); margin: 18px 0 6px; }
.alist { list-style: none; margin: 0; padding: 0; background: var(--p-card); border: 1px solid var(--p-line); border-radius: 12px; overflow: hidden; }
.alist li + li { border-top: 1px solid var(--p-line); }
.arow { display: flex; align-items: flex-start; gap: 10px; width: 100%; background: none; border: 0; margin: 0; padding: 10px 14px; font: inherit; color: inherit; text-align: left; cursor: pointer; }
.arow:hover { background: color-mix(in srgb, var(--p-primary) 6%, transparent); }
.arow:focus-visible { outline: 2px solid var(--p-primary); outline-offset: -2px; }
.arow .at { color: var(--p-text2); font-size: 13px; min-width: 46px; padding-top: 1px; font-variant-numeric: tabular-nums; }
.arow .dot { width: 8px; height: 8px; border-radius: 50%; margin-top: 7px; flex: none; background: var(--p-line); }
.arow.ok .dot { background: var(--p-ok); }
.arow.refused .dot, .arow.failed .dot { background: var(--p-err); }
.arow.warn .dot { background: var(--p-warn); }
.arow.refused .say, .arow.failed .say { color: var(--p-err); }
.arow .txt { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.arow .meta { display: block; font-size: 12px; color: var(--p-text2); margin-top: 1px; }
.arow .chev { color: var(--p-text2); margin-top: 1px; }
.amore { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin: 14px 0; }
.dialog.sheet { max-width: 560px; }
.dialog .raw { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
.dialog .raw dd { white-space: pre-wrap; }
.aret { margin-top: 22px; }
.aret .row2 > * { min-width: 160px; }
.ledger .seeall { margin-top: 8px; }
`;

/** A share someone can use now, or soon: the tab's count and "On now". */
const isOn = (s) => (s.status === "active" || s.status === "not_yet") && s.verified !== false;
const SHOW_FIRST = 20;
/* Can people reach you? (reach.py): the pill in the header, by level. */
const REACH_PILL = lazy(() => ({
  good: [tr("common.people_can_reach_you"), "ok"], warn: [tr("common.links_not_encrypted"), "warn"],
  home: [tr("common.links_work_only_at_home"), "warn"], bad: [tr("common.links_won_t_open_from_outside"), "err"],
  unsure: [tr("common.can_people_reach_you"), "muted"],
}));
const ADDRESS_CHOICES = lazy(() => ([["auto", tr("common.automatic")], ["external", tr("common.outside_address")], ["internal", tr("common.home_network_only")],
  ["custom", tr("common.my_own_https_address")]]));
const ADDRESS_SAY = lazy(() => ({
  auto: tr("common.the_address_home_assistant_uses_for"),
  external: tr("common.always_the_outside_address_set_in"),
  internal: tr("common.the_home_network_address_the_link"),
  custom: tr("common.a_domain_of_your_own_that"),
}));
const AGAIN_DURS = () => [["same", tr("common.same_length_as_before"), undefined], ["3h", tr("common.n3_hours"), 3],
  ["tonight", tr("common.tonight_until_06_00"), hoursUntilMorning()], ["24h", tr("common.n24_hours"), 24], ["7d", tr("common.n7_days"), 168],
  ["forever", tr("common.no_end_2"), null]];
const PRESET_DURS = () => [["3h", tr("common.n3_hours"), 3], ["24h", tr("common.n24_hours"), 24], ["7d", tr("common.n7_days"), 168], ["forever", tr("common.no_end_2"), null]];  // shares on now listed before "Show N more"
const TABS = lazy(() => ([["shared", tr("common.shared_by_me")], ["new", tr("common.new_share")], ["received", tr("common.received")], ["activity", tr("common.activity")]]));
// Activity: what the server's groups are called (the server sends them too; a group it adds later still shows)
const ACT_SOURCES = lazy(() => ({ phone: tr("common.on_a_phone"), home: tr("common.from_another_home"), assistant: tr("common.by_an_assistant"), owner: tr("common.by_you"), system: tr("common.by_xenia") }));
const ACT_OUTCOMES = lazy(() => ({ ok: tr("common.done"), refused: tr("common.refused"), failed: tr("common.failed"), warn: tr("common.needs_a_look"), info: tr("common.note") }));
const RETENTION = lazy(() => ([[3, tr("common.n3_months")], [6, tr("common.n6_months")], [12, tr("common.n12_months")], [24, tr("common.n24_months")], [0, tr("common.forever")]]));

/* ===================================================================== panel */
class XeniaPanel extends HTMLElement {
  constructor() {
    super();
    this._hass = null;
    this._narrow = false;
    this._tab = "shared";
    this._info = null;
    this._infoSig = "";
    this._dash = null;          // xenia/dashboards result, loaded when needed
    this._dashErr = null;
    this._ledgers = new Map();  // share id -> rows | "loading" | {error}
    this._act = {                // the Activity tab
      f: { groups: new Set(), share: "", person: "", from: "", to: "", q: "" },
      entries: [], cursor: null, more: false, busy: false, error: null, reached: null, seq: 0, loaded: false,
      groups: null, verify: null, attention: null, settings: null,
    };
    this._open = new Set();     // share ids whose activity is expanded
    // Collapsed first: a share is one line until the owner opens it
    this._cardOpen = new Set();  // share ids whose card is open
    this._endedOpen = false;     // the "Ended" group
    this._offOpen = false;       // the "Not valid" group (changed outside HA)
    this._homeOpen = false;      // the "This home" card
    this._showAll = false;       // past the first SHOW_FIRST shares on now
    this.expandAll = false;      // dev screenshots only (.dev/panel_cdp.py): every card open
    this._peopleOpen = new Set(); // share ids whose sign-in section is expanded
    this._pDraft = new Map();   // share id -> {name, code} typed in "Add person"
    this._pendingRm = null;     // "shareId:personId" waiting for a yes
    this._form = this._freshForm();
    this._live = new Map();     // entity id -> [state text spans]
    this._recv = null;          // xenia/received links, null until loaded
    this._recvErr = null;
    this._recvBlocks = new Map(); // link id -> block (DOM kept between polls)
    this._recvTimer = null;
    this._built = false;
    this._timer = null;
    this._reach = null;          // xenia/reach: can people reach you?
    this._reachAt = 0;
    this._presets = null;        // ready-made shares, loaded with the New share tab
    this._presetUse = null;      // the ready-made share being used (its id)
    this._onVis = () => {
      if (document.visibilityState !== "visible") return;
      this._refresh();
      if (this._tab === "received") this._loadReceived();
    };
    this._onKey = (ev) => { if (ev.key === "Escape" && this._dialog) this._closeDialog(); };
    this._conn = null;
    this._onReady = () => {
      this._refresh();
      if (this._tab === "received") this._loadReceived();
    };
  }

  /* ------------------------------------------------------------ properties */
  set hass(h) {
    const first = !this._hass;
    this._hass = h;
    if (this.isConnected) this._watchConn();
    if (h && h.language && h.language !== this._language) {
      this._language = h.language;
      const was = I18N.lang;
      const base = (c) => String(c || "").toLowerCase().split(/[-_]/)[0];
      if (h.language !== was) {
        // English (or the language guessed from the page) is there already: draw now unless
        // Home Assistant shows another language, then draw once its words are in.
        const ready = I18N.use(h.language).then((l) => {
          this._langWait = null;
          if (!this._built && this._hass) { this._build(); this._refresh(); } else if (l !== was) this._relang();
        });
        if (first && base(h.language) !== base(was)) { this._langWait = ready; return; }
      }
    }
    if (first) { this._build(); this._refresh(); return; }
    this._updateLive();
  }

  /** Home Assistant switched language while the panel was open: draw it again in the new one. */
  _relang() {
    if (!this._built) return;
    this._built = false;
    this._infoSig = null;
    this._recvBlocks = new Map();
    this._actBuilt = false;
    this._build();
    this._refresh();
  }
  get hass() { return this._hass; }

  set narrow(v) {
    this._narrow = !!v;
    if (this._root) {
      this._root.classList.toggle("narrow", this._narrow);
      this._menuBtn.hidden = !this._narrow;
    }
  }
  get narrow() { return this._narrow; }

  set route(v) { this._route = v; }
  get route() { return this._route; }
  set panel(v) { this._panel = v; }
  get panel() { return this._panel; }

  connectedCallback() {
    // Home Assistant may set hass, narrow, route and panel before this element is defined
    // (it waits for the words, above): such a value sits on the element itself, hiding the
    // setter. Take it through the setter now.
    for (const k of ["narrow", "route", "panel", "hass"]) {
      if (Object.prototype.hasOwnProperty.call(this, k)) {
        const v = this[k];
        delete this[k];
        this[k] = v;
      }
    }
    if (this._hass && !this._built && !this._langWait) this._build();
    if (!this._timer) {
      this._timer = setInterval(() => {
        if (document.visibilityState === "visible") this._refresh();
      }, 30000);
    }
    document.addEventListener("visibilitychange", this._onVis);
    document.addEventListener("keydown", this._onKey);
    this._watchConn();
    if (this._built && this._hass) {
      this._refresh();
      if (this._tab === "received") this._startRecvPoll();
    }
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    this._timer = null;
    this._stopRecvPoll();
    document.removeEventListener("visibilitychange", this._onVis);
    document.removeEventListener("keydown", this._onKey);
    if (this._conn) this._conn.removeEventListener("ready", this._onReady);
    this._conn = null;
  }

  /** The companion app drops the websocket when it goes to the background; what was asked
   * then fails with "Connection lost". When Home Assistant's connection is ready again,
   * ask again at once (which also takes the banner away). */
  _watchConn() {
    const c = this._hass && this._hass.connection;
    if (!c || c === this._conn || typeof c.addEventListener !== "function") return;
    if (this._conn) this._conn.removeEventListener("ready", this._onReady);
    this._conn = c;
    c.addEventListener("ready", this._onReady);
  }

  /* --------------------------------------------------------------- shell */
  _build() {
    if (this._built) return;
    this._built = true;
    const sr = this.shadowRoot || this.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = STYLE;
    this._root = el("div", { class: this._narrow ? "narrow" : "" });
    this._menuBtn = el("button", {
      class: "menu", title: tr("panel.menu"), "aria-label": tr("panel.open_the_sidebar"),
      onclick: () => this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true })),
    }, icon("menu"));
    this._menuBtn.hidden = !this._narrow;
    this._homeName = el("span", { class: "home" });
    this._reachBtn = el("button", { class: "pill muted reach", hidden: true, "data-fk": "reach",
      onclick: () => this._reachDialog() });
    const top = el("div", { class: "top" }, this._menuBtn, el("h1", { text: "Xenia" }), this._reachBtn, this._homeName);
    this._tabBtns = {};
    const tabs = el("div", { class: "tabs", role: "tablist" });
    for (const [key, name] of TABS()) {
      const b = el("button", {
        class: "tab", role: "tab", text: name, "aria-selected": String(this._tab === key),
        onclick: () => this._setTab(key),
      });
      this._tabBtns[key] = b;
      tabs.appendChild(b);
    }
    this._banner = el("div", { class: "banner", role: "alert", hidden: true });
    this._bannerMsg = el("div", { class: "msg" });
    this._banner.append(icon("warn"), this._bannerMsg,
      el("button", { class: "x", title: tr("panel.dismiss"), "aria-label": tr("panel.dismiss"), onclick: () => this._showError(null) }, icon("close")));
    this._areas = {
      shared: el("section", { role: "tabpanel" }),
      new: el("section", { role: "tabpanel" }),
      received: el("section", { role: "tabpanel" }),
      activity: el("section", { role: "tabpanel", "aria-label": tr("panel.activity") }),
    };
    const main = el("main", null, this._banner, this._areas.shared, this._areas.new, this._areas.received,
      this._areas.activity);
    this._root.append(top, tabs, main);
    sr.replaceChildren(style, this._root);
    this._buildReceived();
    this._buildActivity();
    this._setTab(this._tab);
  }

  _setTab(key) {
    this._tab = key;
    for (const [k] of TABS()) {
      this._tabBtns[k].setAttribute("aria-selected", String(k === key));
      this._areas[k].hidden = k !== key;
    }
    if (key === "shared") this._renderShared();
    if (key === "new") this._renderNew();
    if (key === "received") { this._renderReceived(); this._startRecvPoll(); } else this._stopRecvPoll();
    if (key === "activity") this._actShow();
  }

  _syncNewTab() {
    if (!this._tabBtns) return;
    const f = this._form;
    this._tabBtns.new.textContent = f.editId && !f.result ? tr("panel.edit_share") : tr("panel.new_share");
  }

  /** The red banner. `what` names what failed ("Could not load your shares"); an error
   * that is not already a sentence is always shown after it, and written to the Home
   * Assistant log (debug) as well. */
  _showError(e, what) {
    if (!this._banner) return;
    if (!e) { this._banner.hidden = true; this._bannerOf = null; return; }
    if (typeof e === "string" && !what) {
      this._bannerMsg.textContent = errText(e);     // already a sentence (errText only tidies it)
    } else {
      this._bannerMsg.textContent = this._fail(what || tr("panel.could_not_finish_that"), e);
    }
    this._bannerOf = what || null;
    this._banner.hidden = false;
  }

  /** "What failed: why", for the screen; the raw error goes to the Home Assistant log. */
  _fail(what, e) {
    const text = errText(e);
    this._report(what, text, e);
    return `${what}: ${text}`;
  }

  /** Write a failure to the Home Assistant log (xenia/panel_error, logged at debug). When
   * the connection is down it waits for the next good answer. Never shown, never throws. */
  _report(what, text, e) {
    const item = { type: "xenia/panel_error", what: String(what).slice(0, 120), text: String(text).slice(0, 500),
      detail: errDetail(e), tab: this._tab || "" };
    const sig = `${item.what}|${item.text}`;
    const now = Date.now();
    this._reported = this._reported || new Map();
    if (now - (this._reported.get(sig) || 0) < 60000) return;
    this._reported.set(sig, now);
    this._reports = (this._reports || []).concat([item]).slice(-5);
    this._flushReports();
  }

  async _flushReports() {
    if (!this._hass || this._flushing || !(this._reports || []).length) return;
    this._flushing = true;
    try {
      while (this._reports.length) {
        await this._hass.callWS(this._reports[0]);
        this._reports.shift();
      }
    } catch (err) {
      // Home Assistant answered (a word for a code): it will not take this one, drop it.
      // Not connected: kept for the next good answer.
      if (err && typeof err.code === "string") this._reports.shift();
    } finally {
      this._flushing = false;
    }
  }

  _toast(text) {
    if (this._toastEl) this._toastEl.remove();
    clearTimeout(this._toastT);
    this._toastEl = el("div", { class: "toast", role: "status", text });
    this.shadowRoot.appendChild(this._toastEl);
    this._toastT = setTimeout(() => { if (this._toastEl) { this._toastEl.remove(); this._toastEl = null; } }, 2200);
  }

  async _ws(msg) {
    return this._hass.callWS(msg);
  }

  /* ---------------------------------------------------------------- data */
  async _refresh() {
    if (!this._hass) return;
    if (this._refreshing) { this._refreshAgain = true; return; }
    this._refreshing = true;
    this._refreshAgain = false;
    try {
      const info = await this._ws({ type: "xenia/info" });
      this._info = info;
      if (this._bannerOf === REFRESH_FAIL()) this._showError(null);   // the connection is back
      this._flushReports();
      if (!this._reach || Date.now() - this._reachAt > 5 * 60 * 1000) this._loadReach(false);
      this._homeName.textContent = info.home || "";
      this._paintRecovery();      // kit state and paused shares, without touching what is typed
      const tabBadge = (info.shares || []).filter(isOn).length;   // the same count as "On now"
      this._tabBtns.shared.textContent = tabBadge ? tr("panel.shared_by_me_tabbadge", { count: tabBadge }) : tr("panel.shared_by_me");
      const sig = JSON.stringify([info.shares, info.external]);
      if (sig !== this._infoSig) {
        this._infoSig = sig;
        this._renderShared();
        this._renderExternalNote();
        for (const id of this._open) this._loadLedger(id);
        if (this._tab === "activity" && this._actShare && !this._actShare.matches(":focus")
            && !this._actPerson.matches(":focus")) this._actFillSelects();
      } else {
        this._tickTimes();
      }
    } catch (e) {
      this._showError(e, REFRESH_FAIL());
    } finally {
      this._refreshing = false;
      if (this._refreshAgain) this._refresh();
    }
  }

  /* ------------------------------------------------- can people reach you? */
  async _loadReach(force) {
    this._reachAt = Date.now();
    try {
      this._reach = await this._ws({ type: "xenia/reach", force: !!force });
    } catch (e) {
      this._reach = null;
    }
    this._paintReach();
    return this._reach;
  }

  _paintReach() {
    const r = this._reach;
    if (!this._reachBtn) return;
    this._reachBtn.hidden = !r;
    if (r) {
      const [t, c] = REACH_PILL()[r.level] || REACH_PILL().unsure;
      this._reachBtn.textContent = t;
      this._reachBtn.className = `pill ${c} reach`;
      this._reachBtn.title = r.say;
    }
    for (const n of this.shadowRoot.querySelectorAll("[data-reach]")) this._fillReachNote(n);
  }

  /** The warning shown before a link is handed out: only when links can't open from outside. */
  _reachNote() {
    const n = el("div", { class: "note reachnote", "data-reach": "", role: "status", hidden: true });
    this._fillReachNote(n);
    return n;
  }

  _fillReachNote(n) {
    const r = this._reach;
    const show = !!(r && (r.level === "bad" || r.level === "home" || r.level === "warn"));
    n.hidden = !show;
    if (!show) return;
    n.classList.toggle("bad", r.level === "bad");
    n.replaceChildren(icon("warn"), el("div", null, el("span", { text: `${r.say} ` }),
      el("button", { class: "disc", text: tr("reach.check_again"), onclick: async (ev) => {
        ev.currentTarget.disabled = true;
        await this._loadReach(true);
        this._toast(this._reach && this._reach.level === "good" ? tr("reach.people_can_reach_you") : tr("reach.checked"));
      } })));
  }

  _reachDialog() {
    const r = this._reach;
    if (!r) return;
    const close = el("button", { class: "btn primary", text: tr("reach.done"), onclick: () => this._closeDialog() });
    const again = el("button", { class: "btn", text: tr("reach.check_again"), onclick: async () => {
      again.disabled = true;
      again.textContent = tr("reach.checking");
      await this._loadReach(true);
      this._reachDialog();
    } });
    const seen = r.seen && r.seen.at ? tr("reach.a_link_was_last_opened_from", { ago: agoText(parseTime(r.seen.at)), how: r.seen.https ? "https" : tr("reach.plain_http") }) : tr("reach.no_link_has_been_opened_from");
    const body = [el("p", { text: r.say }),
      el("p", { class: "muted small", text: r.url ? tr("reach.the_address_in_your_links_url", { url: r.url }) : tr("reach.your_links_carry_the_home_network") }),
      el("p", { class: "muted small", text: seen }),
      el("p", { class: "muted small", text: tr("reach.checked_from_this_home_to_be") })];
    if (r.guide) body.push(el("p", { class: "small" }, el("a", { href: r.guide, target: "_blank", rel: "noreferrer", text: tr("reach.how_to_make_links_work_from") })));
    this._openDialog(el("div", { class: "dialog", role: "dialog", "aria-modal": "true" },
      el("h3", { text: (REACH_PILL()[r.level] || REACH_PILL().unsure)[0] }), ...body,
      el("div", { class: "actions" }, again, close)), close);
  }

  /** The home on a share's link comes in each share row (`home`); a home_set or
   *  co_owner reply carries the new one before the next refresh. */
  _setHome(id, home) {
    const row = ((this._info && this._info.shares) || []).find((x) => x.id === id);
    if (row) row.home = home || {};
  }

  /** Put a share row returned by the server into the list and redraw. */
  _putShare(row) {
    if (!row || !row.id || !this._info) return;
    const list = this._info.shares || (this._info.shares = []);
    const i = list.findIndex((s) => s.id === row.id);
    if (i >= 0) list[i] = row; else list.unshift(row);
    this._renderShared();
  }

  _tickTimes() {
    const now = Date.now();
    for (const span of this.shadowRoot.querySelectorAll("[data-until]")) {
      const d = new Date(span.dataset.until);
      span.textContent = d.getTime() > now ? tr("reach.ends_in_left_when", { left: fmtLeft(d.getTime() - now), when: fmtWhen(d) }) : tr("reach.ended_when", { when: fmtWhen(d) });
    }
  }

  _updateLive() {
    const h = this._hass;
    if (!h) return;
    for (const [eid, spans] of this._live) {
      const t = stateText(h.states[eid]);
      for (const s of spans) if (s.textContent !== t) s.textContent = t;
    }
    for (const b of this._recvBlocks.values()) {
      for (const c of b.cardEls) c.hass = h;
      for (const [eid, span] of b.spans) setText(span, h.states[eid] ? stateText(h.states[eid]) : tr("reach.not_here_yet"));
    }
  }

  /* ========================================================== Shared by me */
  _renderShared() {
    const area = this._areas.shared;
    if (!area || area.hidden) return;
    const focusKey = this.shadowRoot.activeElement && this.shadowRoot.activeElement.dataset
      ? this.shadowRoot.activeElement.dataset.fk : null;
    const kids = [];
    if (!this._info) {
      kids.push(el("div", { class: "spin", text: tr("shared.loading") }));
    } else if (!this._info.shares.length) {
      kids.push(el("div", { class: "card empty" },
        el("p", { text: tr("shared.you_have_not_shared_anything_yet") }),
        el("button", { class: "btn primary", text: tr("shared.make_a_share"), onclick: () => this._setTab("new") })));
    } else {
      const live = (s) => s.status === "active" || s.status === "not_yet";
      const active = this._info.shares.filter(isOn);
      const off = this._info.shares.filter((s) => live(s) && s.verified === false);
      const ended = this._info.shares.filter((s) => !live(s));
      // Collapsed-first: one line per share, the first SHOW_FIRST of those on now,
      // the ended ones folded under one line. A card opens when its line is clicked.
      if (active.length) kids.push(el("h2", { class: "sect", text: tr("shared.on_now_active_count", { active_count: active.length }) }));
      const shown = this._showAll || this.expandAll ? active : active.slice(0, SHOW_FIRST);
      for (const s of shown) kids.push(this._shareCard(s));
      if (shown.length < active.length) {
        kids.push(el("div", { class: "more" }, el("button", { class: "btn", "data-fk": "more",
          text: tr("shared.show_length_more", { n: active.length - shown.length }), onclick: () => { this._showAll = true; this._renderShared(); } })));
      }
      if (off.length) {
        const open = this._offOpen || this.expandAll;
        kids.push(el("div", { class: "group" }, el("button", { class: "rowbtn", "aria-expanded": String(open), "data-fk": "off",
          onclick: () => { this._offOpen = !this._offOpen; this._renderShared(); } },
          icon("chev", "chev"), el("span", { class: "sect", text: tr("shared.not_valid_changed_outside_home_assistant", { off_count: off.length }) }),
          el("span", { class: "flag" }, icon("warn")),
          open ? null : el("span", { class: "sum", text: tr("shared.changed_outside_home_assistant_nobody_can") }))));
        if (open) for (const s of off) kids.push(this._shareCard(s));
      }
      if (ended.length) {
        const open = this._endedOpen || this.expandAll;
        kids.push(el("div", { class: "group" }, el("button", { class: "rowbtn", "aria-expanded": String(open), "data-fk": "ended",
          onclick: () => { this._endedOpen = !this._endedOpen; this._renderShared(); } },
          icon("chev", "chev"), el("span", { class: "sect", text: tr("shared.ended_ended_count", { ended_count: ended.length }) }),
          open ? null : el("span", { class: "sum", text: tr("shared.turned_off_or_past_their_end") }))));
        if (open) for (const s of ended) kids.push(this._shareCard(s));
      }
    }
    if (this._info && (this._info.scifx || this._info.authority)) kids.push(this._homeCard(this._info.scifx, this._info.authority));
    area.replaceChildren(...kids);
    if (focusKey) {
      const f = area.querySelector(`[data-fk="${CSS.escape(focusKey)}"]`);
      if (f) f.focus();
    }
  }

  /** This home, as Xenia writes it underneath: its identity, what is described, and the export. */
  _homeCard(x, authority) {
    const facts = el("dl", { class: "facts" });
    const fact = (k, v) => facts.append(el("dt", { text: k }), typeof v === "string" ? el("dd", { text: v }) : el("dd", null, v));
    if (authority) {
      // What another home pastes to name this one (co-owner, and later more).
      fact(tr("shared.name_for_other_homes"), el("span", null, el("span", { class: "code", "data-authority": "", text: authority }), " ",
        el("button", { class: "disc", text: tr("shared.copy"), "data-fk": "home:auth",
          onclick: async () => { if (await copyText(authority)) this._toast(tr("shared.copied")); else this._showError(tr("shared.could_not_copy_select_it_and")); } })));
    }
    if (x) {
      fact(tr("shared.identity"), x.id);
      fact(tr("shared.described"), tr("shared.count_in_count2", { n: tr("shared.n_things", { n: x.things }), n2: tr("shared.n_rooms", { n: x.rooms }) }));
      fact(tr("shared.permissions"), tr("shared.count_active", { n: tr("shared.n_signed_grants", { n: x.grants_active }) }) +
        (x.grants > x.grants_active ? tr("shared.grants_ended_kept", { grants: x.grants - x.grants_active }) : ""));
      fact(tr("shared.history"), x.history_ok ? x.history : tr("shared.needs_attention_the_history_does_not"));
      if (x.received) fact(tr("shared.received"), tr("shared.n_homes_shares", { n: x.received }));
    }
    const open = this._homeOpen || this.expandAll;
    const sum = x ? tr("shared.count_in_count2_2", { n: tr("shared.n_things", { n: x.things }), n2: tr("shared.n_rooms", { n: x.rooms }) }) +
      (x.history_ok ? tr("shared.history_checks_out") : tr("shared.history_needs_attention")) : tr("shared.its_name_for_other_homes");
    const head = el("button", { class: "rowbtn", "aria-expanded": String(open), "data-fk": "home:open",
      onclick: () => { this._homeOpen = !this._homeOpen; this._renderShared(); } },
      icon("chev", "chev"), el("span", { class: "sect", text: tr("shared.this_home") }),
      open ? null : el("span", { class: "sum", text: sum }),
      x && !x.history_ok ? el("span", { class: "flag", title: tr("shared.the_history_does_not_check_out") }, icon("warn")) : null);
    if (!open) return el("div", { class: "card compact", "data-card": "home" }, head);
    const btn = x ? el("button", { class: "btn", text: tr("shared.export_my_home_scifx"), onclick: () => this._exportHome(btn) }) : null;
    return el("div", { class: "card", "data-card": "home" },
      head,
      el("p", { class: "muted small", text: x
        ? tr("shared.xenia_keeps_a_description_of_this")
        : tr("shared.another_home_names_this_one_by") }),
      facts, btn ? el("div", { class: "actions" }, btn) : null, this._recoveryBox());
  }

  /* -------- recovery kit, key rotation, recovering a home, paused shares
   * Built once and moved into each redraw of the "This home" card, so a passphrase
   * being typed is never wiped by a refresh. A passphrase lives only in the input and
   * in the one call that sends it: never in the panel's state, never in storage. */
  _recoveryBox() {
    if (this._rec) { this._paintRecovery(); return this._rec.root; }
    const r = this._rec = { open: false };
    r.status = el("div", { class: "small", "data-kit": "" });
    r.btn = el("button", { class: "btn", "aria-expanded": "false", "data-fk": "home:rec", onclick: () => this._toggleRec() });
    r.stage = el("div");
    r.body = el("div", { hidden: true }, r.stage);
    r.paused = el("div", { "data-paused": "" });
    r.root = el("div", { class: "sub", "data-recovery": "" },
      el("h3", { text: tr("recovery.recovery_kit") }),
      el("div", { class: "row2 morehead" }, r.status, r.btn), r.body, r.paused);
    this._paintRecovery();
    return r.root;
  }

  _recState() {
    const rec = (this._info && this._info.recovery) || {};
    return { kit: rec.kit || { state: "none" }, paused: rec.paused || [], restore: rec.restore || null };
  }

  _paintRecovery() {
    const r = this._rec;
    if (!r) return;
    const { kit, paused, restore } = this._recState();
    let line;
    if (kit.state === "saved") {
      line = tr("recovery.saved_when", { when: whenIn(parseTime(kit.saved_at)) });
      if (kit.rotated_at) line += tr("recovery.key_last_rotated_when", { when: whenIn(parseTime(kit.rotated_at)) });
    } else if (kit.state === "made") {
      line = tr("recovery.made_but_not_confirmed_as_saved");
    } else {
      line = tr("recovery.not_saved_yet_without_one_a");
    }
    if (kit.key_rolled_back) line += tr("recovery.this_box_s_key_is_older");
    r.status.replaceChildren(kit.state === "saved" && !kit.key_rolled_back ? el("span", { text: line })
      : el("span", { class: "warnline", style: "margin:0;color:var(--p-warn)" }, icon("warn"), el("span", { text: line })));
    r.btn.textContent = r.open ? tr("recovery.hide") : (kit.state === "saved" ? tr("recovery.kit_and_key") : tr("recovery.make_a_kit"));
    r.btn.setAttribute("aria-expanded", String(r.open));
    r.body.hidden = !r.open;
    if (r.open && !r.stage.childNodes.length) this._recMenu();
    // Paused after a restore: one row per share, each confirmed by the owner.
    if (!paused.length) { r.paused.replaceChildren(); return; }
    const ul = el("ul", { class: "plist" });
    for (const p of paused) {
      ul.appendChild(el("li", null, el("div", { class: "who" }, el("b", { text: p.label || p.id }),
        el("span", { class: "muted small", text: tr("recovery.count_to_control_paused_since", { n: tr("recovery.n_devices", { n: (p.control || []).length }), since: p.since ? tr("recovery.since_when", { when: whenIn(parseTime(p.since)) }) : "" }) })),
      el("button", { class: "btn", text: tr("recovery.confirm"), "data-fk": `home:pz:${p.id}`, onclick: (ev) => this._confirmPaused([p.id], ev.currentTarget) })));
    }
    const from = restore && restore.from ? tr("recovery.of_when", { when: whenIn(parseTime(restore.from)) }) : "";
    r.paused.replaceChildren(el("div", { class: "sub" },
      el("h3", { text: tr("recovery.paused_after_a_restore_paused_count", { paused_count: paused.length }) }),
      el("p", { class: "muted small", text: tr("recovery.this_home_was_restored_from_a", { from }) }),
      ul,
      paused.length > 1 ? el("div", { class: "actions" }, el("button", { class: "btn", text: tr("recovery.confirm_all"), "data-fk": "home:pzall",
        onclick: (ev) => this._confirmPaused(paused.map((p) => p.id), ev.currentTarget) })) : null));
  }

  async _confirmPaused(ids, btn) {
    if (btn) btn.disabled = true;
    try {
      const r = await this._ws({ type: "xenia/guard_confirm", share_ids: ids });
      if (this._info) this._info.recovery = { kit: r.kit, paused: r.paused, restore: r.restore };
      this._toast(r.confirmed && r.confirmed.length ? tr("recovery.confirmed_control_works_again_confirmed_count", { confirmed_count: r.confirmed.length }) : tr("recovery.nothing_to_confirm"));
      this._paintRecovery();
    } catch (e) {
      if (btn) btn.disabled = false;
      this._showError(tr("recovery.could_not_confirm_error", { error: errText(e) }));
    }
    this._refresh();
  }

  _toggleRec(open) {
    const r = this._rec;
    r.open = open === undefined ? !r.open : open;
    if (!r.open) r.stage.replaceChildren();   // drops anything typed, passphrases included
    this._paintRecovery();
  }

  /** Open the kit section at "Make a kit" (from a share that needs one). */
  _openRecovery() {
    this._homeOpen = true;
    this._setTab("shared");
    this._renderShared();
    this._recoveryBox();
    this._toggleRec(true);
    this._recMake(this._recState().kit.state === "saved");
    this._rec.root.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  _recMenu() {
    const r = this._rec;
    const { kit } = this._recState();
    const shares = (this._info && this._info.shares) || [];
    const fresh = kit.state === "none" && !shares.some((s) => s.status === "active" || s.status === "not_yet");
    const acts = el("div", { class: "actions" },
      el("button", { class: kit.state === "saved" ? "btn" : "btn primary", text: kit.state === "saved" ? tr("recovery.replace_kit") : tr("recovery.make_a_kit"),
        onclick: () => this._recMake(kit.state === "saved") }),
      kit.state === "saved" ? el("button", { class: "btn", text: tr("recovery.rotate_key_now"), onclick: () => this._recRotate() }) : null,
      el("button", { class: "btn", text: fresh ? tr("recovery.recover_my_home") : tr("recovery.recover_my_home_2"),
        onclick: () => (fresh ? this._recRecover() : this._recRecoverAsk()) }));
    r.stage.replaceChildren(
      el("p", { class: "muted small", text: tr("recovery.the_kit_is_a_small_file") }),
      acts);
  }

  /** A step of the kit section: a title, a sentence, fields, and an error line. */
  _recStep(title, say, fields, okText, onOk) {
    const r = this._rec;
    const errEl = el("div", { class: "failure", role: "alert", hidden: true });
    const ok = el("button", { class: "btn primary", text: okText });
    const cancel = el("button", { class: "btn", text: tr("recovery.cancel"), onclick: () => { r.stage.replaceChildren(); this._recMenu(); } });
    ok.addEventListener("click", async () => {
      errEl.hidden = true;
      ok.disabled = true; cancel.disabled = true;
      const was = ok.textContent;
      ok.textContent = tr("recovery.working");
      try {
        await onOk((t) => { throw new Error(t); });
      } catch (e) {
        errEl.textContent = errText(e);
        errEl.hidden = false;
        ok.disabled = false; cancel.disabled = false; ok.textContent = was;
      }
    });
    r.stage.replaceChildren(el("p", { class: "step", style: "margin-top:12px", text: title }),
      el("p", { class: "muted small", text: say }), ...fields, el("div", { class: "actions" }, cancel, ok), errEl);
    const first = r.stage.querySelector("input");
    if (first) first.focus();
  }

  _pwField(id, label, hint) {
    const inp = el("input", { type: "password", id, autocomplete: "new-password", spellcheck: false, maxlength: "1024",
      placeholder: hint || "" });
    return [el("label", { class: "field", for: id, text: label }), inp];
  }

  _fileField(id, label, accept) {
    const inp = el("input", { type: "file", id, accept });
    return [el("label", { class: "field", for: id, text: label }), inp];
  }

  _whyField(name, choices) {
    const seg = el("div", { class: "seg", role: "group", "aria-label": tr("recovery.what_happened") });
    for (const [v, t] of choices) {
      seg.appendChild(el("button", { "data-why": v, text: t, "aria-pressed": String(v === choices[0][0]),
        onclick: () => { for (const b of seg.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.why === v)); } }));
    }
    return [el("label", { class: "field", text: name }), seg];
  }

  _recMake(replace) {
    const [l1, p1] = this._pwField("kit-pw1", tr("recovery.passphrase_10_or_more_characters"), tr("recovery.something_long_you_will_remember"));
    const [l2, p2] = this._pwField("kit-pw2", tr("recovery.the_same_passphrase_again"));
    this._recStep(replace ? tr("recovery.replace_the_kit") : tr("recovery.make_a_recovery_kit"),
      replace ? tr("recovery.the_old_kit_stops_working_save")
        : tr("recovery.choose_a_passphrase_you_will_remember"),
      [l1, p1, l2, p2], tr("recovery.make_the_kit"), async (fail) => {
        const pass = p1.value;
        const again = p2.value;
        p1.value = ""; p2.value = "";
        if (pass.trim().length < 10) { p1.focus(); fail(tr("recovery.use_a_passphrase_of_at_least")); }
        if (pass !== again) { p1.focus(); fail(tr("recovery.the_two_passphrases_are_not_the")); }
        const res = await this._ws({ type: "xenia/kit_make", passphrase: pass });
        this._recSave(res, replace ? tr("recovery.new_kit_made") : tr("recovery.kit_made"));
      });
  }

  /** Save the kit file the server just made, then confirm it was saved. */
  _recSave(res, title, extra) {
    const r = this._rec;
    if (res.recovery && this._info) this._info.recovery = res.recovery;
    const name = res.name || "xenia-recovery-kit.json";
    const download = () => {
      const url = URL.createObjectURL(new Blob([res.kit], { type: "application/json" }));
      const a = el("a", { href: url, download: name });
      this.shadowRoot.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    };
    download();
    const word = el("input", { type: "text", id: "kit-check", maxlength: "12", autocomplete: "off", spellcheck: false,
      placeholder: tr("recovery.six_letters"), style: "max-width:200px" });
    const file = el("input", { type: "file", id: "kit-file", accept: ".json,application/json" });
    const errEl = el("div", { class: "failure", role: "alert", hidden: true });
    const send = async (check) => {
      errEl.hidden = true;
      try {
        const rec = await this._ws({ type: "xenia/kit_confirm", check });
        if (this._info) this._info.recovery = rec;
        r.stage.replaceChildren(el("p", { class: "success", text: tr("recovery.kit_saved_keep_the_passphrase_apart") }),
          el("div", { class: "actions" }, el("button", { class: "btn", text: tr("recovery.done"), onclick: () => this._toggleRec(false) })));
        this._paintRecovery();
        this._refresh();
      } catch (e) {
        errEl.textContent = errText(e);
        errEl.hidden = false;
      }
    };
    file.addEventListener("change", async () => {
      const f = file.files && file.files[0];
      if (!f) return;
      const check = await kitCheck(new Uint8Array(await f.arrayBuffer()));
      if (!check) { errEl.textContent = tr("recovery.this_browser_can_t_read_the"); errEl.hidden = false; return; }
      send(check);
    });
    r.stage.replaceChildren(
      el("p", { class: "success", text: `${title}: ${name}` }),
      ...(extra || []),
      el("p", { class: "small", text: tr("recovery.your_browser_saved_the_file_move") }),
      el("p", { class: "small" }, tr("recovery.check_word"), el("span", { class: "code", "data-check": "", text: res.check }),
        el("span", { class: "muted", text: tr("recovery.write_it_on_a_printed_copy") })),
      el("label", { class: "field", for: "kit-file", text: tr("recovery.the_file_you_saved") }), file,
      el("label", { class: "field", for: "kit-check", text: tr("recovery.or_its_check_word") }),
      el("div", { class: "addrow" }, word,
        el("button", { class: "btn primary", text: tr("recovery.confirm"), onclick: () => send(word.value.trim().toLowerCase()) }),
        el("button", { class: "btn", text: tr("recovery.download_again"), onclick: download })),
      errEl);
    this._paintRecovery();
  }

  async _readFile(inp, how) {
    const f = inp.files && inp.files[0];
    if (!f) return null;
    if (how === "text") return f.text();
    const bytes = new Uint8Array(await f.arrayBuffer());
    let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }

  _recRotate() {
    const [lk, kitIn] = this._fileField("rot-kit", tr("recovery.the_kit_file"), ".json,application/json");
    const [lp, pw] = this._pwField("rot-pw", tr("recovery.its_passphrase"));
    const [lw, why] = this._whyField(tr("recovery.why"), [["routine", tr("recovery.routine")], ["stolen", tr("recovery.the_box_or_the_key_may")]]);
    const [ln, npw] = this._pwField("rot-new", tr("recovery.new_passphrase_for_the_next_kit"));
    this._recStep(tr("recovery.rotate_key_now"),
      tr("recovery.the_kit_s_key_takes_over"),
      [lk, kitIn, lp, pw, lw, why, ln, npw], tr("recovery.rotate_the_key"), async (fail) => {
        const kit = await this._readFile(kitIn, "text");
        if (!kit) fail(tr("recovery.choose_the_kit_file"));
        const pass = pw.value, next = npw.value;
        pw.value = ""; npw.value = "";
        if (!pass) fail(tr("recovery.type_the_kit_s_passphrase"));
        const w = why.querySelector("[aria-pressed=true]").dataset.why;
        const msg = { type: "xenia/rotate", kit, passphrase: pass, why: w };
        if (next) msg.new_passphrase = next;
        const res = await this._ws(msg);
        this._recSave(res, tr("recovery.key_rotated_new_kit", {  }));
      });
  }

  _recRecoverAsk() {
    const n = ((this._info && this._info.shares) || []).filter((s) => s.status === "active" || s.status === "not_yet").length;
    const r = this._rec;
    r.stage.replaceChildren(
      el("p", { class: "step", style: "margin-top:12px", text: tr("recovery.recover_my_home") }),
      el("div", { class: "warnline" }, icon("warn"), el("span", { text: tr("recovery.this_is_for_a_new_box", { n: n ? tr("recovery.with_count_on", { n: tr("recovery.n_shares", { n: n }) }) : "" }) })),
      el("div", { class: "actions" },
        el("button", { class: "btn", text: tr("recovery.cancel"), onclick: () => { r.stage.replaceChildren(); this._recMenu(); } }),
        el("button", { class: "btn danger", text: tr("recovery.continue"), onclick: () => this._recRecover() })));
  }

  _recRecover() {
    const [lk, kitIn] = this._fileField("rec-kit", tr("recovery.the_kit_file"), ".json,application/json");
    const [lp, pw] = this._pwField("rec-pw", tr("recovery.its_passphrase"));
    const [lw, why] = this._whyField(tr("recovery.what_happened_to_the_old_box"), [["lost", tr("recovery.lost_or_broken")], ["stolen", tr("recovery.stolen")]]);
    const [le, zipIn] = this._fileField("rec-zip", tr("recovery.export_my_home_zip_optional"), ".zip,application/zip");
    const [ln, npw] = this._pwField("rec-new", tr("recovery.new_passphrase_for_the_next_kit"));
    this._recStep(tr("recovery.recover_my_home"),
      tr("recovery.this_box_becomes_the_home_in"),
      [lk, kitIn, lp, pw, lw, why, le, zipIn, ln, npw], tr("recovery.recover"), async (fail) => {
        const kit = await this._readFile(kitIn, "text");
        if (!kit) fail(tr("recovery.choose_the_kit_file"));
        const pass = pw.value, next = npw.value;
        pw.value = ""; npw.value = "";
        if (!pass) fail(tr("recovery.type_the_kit_s_passphrase"));
        // An upload, not a websocket message: an export of a home with history is past what one message carries.
        const form = new FormData();
        form.append("kit", kit);
        form.append("passphrase", pass);
        form.append("why", why.querySelector("[aria-pressed=true]").dataset.why);
        if (next) form.append("new_passphrase", next);
        if (zipIn.files && zipIn.files[0]) form.append("export", zipIn.files[0]);
        const resp = await this._hass.fetchWithAuth("/api/xenia-recover", { method: "POST", body: form });
        let res = {};
        try { res = await resp.json(); } catch (_) { /* not JSON */ }
        if (!resp.ok || !res.ok) fail(res.say || tr("recovery.http_status", { status: resp.status }));
        const ended = (res.ended || []).length;
        this._recSave(res, tr("recovery.home_recovered_new_kit"), [el("p", { class: "small", text:
          tr("recovery.this_box_is_now_authority_ended", { authority: res.authority, ended: ended ? tr("recovery.count_from_the_old_box_ended", { n: tr("recovery.n_shares", { n: ended }) }) : tr("recovery.no_shares_had_to_be_ended"), set_aside: (Array.isArray(res.set_aside) ? res.set_aside.length : res.set_aside) ? tr("recovery.what_was_here_before_was_set") : "" }) })]);
      });
  }

  async _exportHome(btn) {
    btn.disabled = true;
    const was = btn.textContent;
    btn.textContent = tr("recovery.exporting");
    try {
      // A plain download: a websocket message cannot carry a home with months of history.
      const res = await this._hass.fetchWithAuth("/api/xenia-export");
      if (!res.ok) {
        let say = tr("recovery.http_status", { status: res.status });
        try { say = (await res.json()).say || say; } catch (_) { /* not JSON */ }
        throw new Error(say);
      }
      const cd = res.headers.get("Content-Disposition") || "";
      const m = /filename="([^"]+)"/.exec(cd);
      const url = URL.createObjectURL(await res.blob());
      const a = el("a", { href: url, download: m ? m[1] : "home.scifx.zip" });
      this.shadowRoot.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      this._toast(tr("recovery.exported"));
    } catch (e) {
      this._toast(tr("recovery.could_not_export_error", { error: errText(e) }));
    } finally {
      btn.disabled = false;
      btn.textContent = was;
    }
  }

  /** One line for a folded share: what, access, until when, who. */
  _shareSummary(s, live) {
    const names = (s.entities || []).map((e) => e.name || e.entity_id);
    const what = names.length > 2 ? `${names.slice(0, 2).join(", ")} +${names.length - 2}` : names.join(", ") || tr("share_card.nothing");
    const ctl = (s.entities || []).filter((e) => e.access === "control").length;
    const access = ctl === 0 ? tr("share_card.see_only") : ctl === names.length ? tr("share_card.can_control") : tr("share_card.controls_ctl_of_names_count", { n: ctl, names_count: names.length });
    const until = parseTime(s.until);
    let when;
    if (s.status === "revoked") when = tr("share_card.turned_off");
    else if (until) when = until.getTime() > Date.now() ? tr("share_card.ends_in_left", { left: fmtLeft(until.getTime() - Date.now()) }) : tr("share_card.ended");
    else when = live ? tr("share_card.no_end") : tr("share_card.ended");
    const bits = [what, access, when];
    if (s.public) bits.push(tr("share_card.is_public"));
    else if (s.auth) bits.push(tr("share_card.n_people", { n: activePeople(s).length }));
    return bits.join(" · ");
  }

  _shareCard(s) {
    const live = s.status === "active" || s.status === "not_yet";
    const broken = s.verified === false;
    const paused = live && !broken && s.paused;
    const [statusText, statusCls] = broken && live ? [tr("share_card.not_valid"), "warn"]
      : paused ? [tr("share_card.paused"), "warn"] : (STATUS()[s.status] || [s.status, "muted"]);
    const open = this.expandAll || this._cardOpen.has(s.id);
    const card = el("div", { class: open ? "card" : "card compact", "data-share": s.id });
    const flag = live && !broken && s.needs_kit ? tr("share_card.can_unlock_or_open_something_this") : null;
    card.appendChild(el("button", { class: "rowbtn share-head", "aria-expanded": String(open), "data-fk": `${s.id}:open`,
      title: open ? tr("share_card.close") : tr("share_card.open_this_share"),
      onclick: () => { if (this._cardOpen.has(s.id)) this._cardOpen.delete(s.id); else this._cardOpen.add(s.id); this._renderShared(); } },
      icon("chev", "chev"),
      el("span", { class: "label", text: s.label }),
      open ? null : el("span", { class: "sum", text: this._shareSummary(s, live) }),
      flag && !open ? el("span", { class: "flag", title: flag, "aria-label": flag }, icon("warn")) : null,
      el("span", { class: "pill " + statusCls, text: statusText })));
    if (!open) return card;

    const facts = el("dl", { class: "facts" });
    const fact = (k, v) => { facts.append(el("dt", { text: k }), typeof v === "string" ? el("dd", { text: v }) : el("dd", null, v)); };
    const names = s.entities.map((e) => e.name || e.entity_id);
    const shown = names.slice(0, 3).join(", ");
    let what = names.length > 3 ? tr("share_card.shown_length_more", { shown, more: names.length - 3 }) : shown || tr("share_card.nothing");
    if (s.follows) what += tr("share_card.follows_its_dashboard_view");
    else if (s.source && s.source.view !== undefined) what += tr("share_card.laid_out_like_a_dashboard_view");
    fact(tr("share_card.what"), what);
    if (s.follows && s.unshared && s.unshared.length) {
      const un = s.unshared.map((eid) => friendly(this._hass, eid));
      const list = un.length > 3 ? tr("share_card.slice_length_more", { shown: un.slice(0, 3).join(", "), more: un.length - 3 }) : un.join(", ");
      fact(tr("share_card.not_shared_yet"), tr("share_card.list_on_the_dashboard_view_but", { list }));
    }
    const ctl = s.entities.filter((e) => e.access === "control").length;
    fact(tr("share_card.access"), ctl === 0 ? tr("share_card.see_only_2") : ctl === s.entities.length ? tr("share_card.can_control_2") : tr("share_card.can_control_ctl_of_entities_count_the", { n: ctl, entities_count: s.entities.length }));
    const until = parseTime(s.until);
    if (s.status === "revoked") {
      fact(tr("share_card.when"), tr("share_card.turned_off_when", { when: fmtWhen(parseTime(s.revoked)) }));
    } else if (until) {
      fact(tr("share_card.when"), el("span", { "data-until": s.until }));
    } else {
      fact(tr("share_card.when"), live ? tr("share_card.no_end_date_stays_on_until") : tr("share_card.no_end_date"));
    }
    const onLink = s.home;
    let uses = s.uses ? (s.uses === 1 ? tr("share_card.opened_once") : tr("share_card.opened_uses_times", { uses: s.uses }))
      : (onLink && onLink.key_id ? tr("share_card.in_use_by_name", { name: onLink.name || tr("share_card.a_home") }) : tr("share_card.not_opened_yet"));
    if (s.max_uses) uses += tr("share_card.limit_max_uses", { max_uses: s.max_uses });
    fact(tr("share_card.use"), uses);
    if (s.last_used) fact(tr("share_card.last_used"), fmtWhen(parseTime(s.last_used)));
    if (s.outside && s.outside.at) {
      fact(tr("share_card.from_outside"), tr("share_card.last_opened_from_outside_ago_over", { ago: agoText(parseTime(s.outside.at)), how: s.outside.https ? "https" : tr("share_card.plain_http_not_encrypted"), by: s.outside.by === "home" ? tr("share_card.by_a_home") : "" }));
    } else if (live && !broken && (s.uses || (onLink && onLink.key_id))) {
      fact(tr("share_card.from_outside"), tr("share_card.not_opened_from_outside_your_home"));
    }
    const ad = s.address || {};
    if (ad.mode && ad.mode !== "auto") {
      fact(tr("share_card.link_address"), `${(ADDRESS_CHOICES().find(([k]) => k === ad.mode) || [0, ad.mode])[1]}${ad.base ? `: ${ad.base}` : ""}${ad.say ? `. ${ad.say}` : ""}`);
    }
    const people = activePeople(s);
    if (s.public) {
      fact(tr("share_card.public"), tr("share_card.anyone_with_the_link_can_see"));
    } else if (s.auth) {
      fact(tr("share_card.sign_in"), people.length
        ? tr("share_card.asks_for_a_code_count_map", { n: tr("share_card.n_people", { n: people.length }), people: people.map((p) => p.name).join(", ") })
        : tr("share_card.asks_for_a_code_nobody_added"));
    } else {
      fact(tr("share_card.sign_in"), tr("share_card.no_code_anyone_with_the_link"));
    }
    const lim = s.limits || {};
    const load = [EVERY_SAY()[lim.every] ? tr("share_card.updates_every_say", { every: EVERY_SAY()[lim.every] }) : tr("share_card.live_updates")];
    if (lim.watchers) load.push(tr("share_card.at_most_watchers_watching_at_once", { watchers: lim.watchers }));
    if (live && s.watching) load.push(tr("share_card.watching_watching_now", { watching: s.watching }));
    if (lim.per_minute) load.push(tr("share_card.per_minute_requests_a_minute_from_one", { per_minute: lim.per_minute }));
    if (lim.quiet) load.push(tr("share_card.opens_counted_per_hour"));
    fact(tr("share_card.load"), load.join(" · "));
    if (lim.announce_quiet) fact(tr("share_card.messages"), tr("share_card.no_spoken_messages_announce_quiet", { announce_quiet: String(lim.announce_quiet).replace("-", " until ") }));   // announce-seam
    const ht = historyText(s.history);
    if (ht) fact(tr("share_card.history"), ht);
    // The limits on this share, one line each.
    const nm = (eid) => ((s.entities || []).find((x) => x.entity_id === eid) || {}).name || eid;
    const ranges = (s.entities || []).filter((x) => x.clamp && Object.keys(x.clamp).length)
      .map((x) => `${nm(x.entity_id)}: ${Object.entries(x.clamp).map(([k, r]) => `${k.replace(/_/g, " ")} ${r[0]}–${r[1]}`).join(", ")}`);
    if (ranges.length) fact(tr("share_card.limits"), ranges.join(" · "));
    const again = (s.entities || []).filter((x) => x.confirm).map((x) => nm(x.entity_id));
    if (again.length) fact(tr("share_card.code_again"), tr("share_card.asked_on_every_use_of_join", { names: again.join(", ") }));
    const wins = activePeople(s).filter((p) => (p.windows || []).length)
      .map((p) => `${p.name}: ${winText(p.windows)}`);
    if (wins.length) fact(tr("share_card.times"), wins.join(" · "));
    if (s.opens_on && s.opens_on.entity_id) fact(tr("share_card.opens_on"), tr("share_card.control_only_while_label_is_state", { label: s.opens_on.label || s.opens_on.entity_id, state: s.opens_on.state }));
    if (s.presence === "zone") fact(tr("share_card.presence"), tr("share_card.home_away_a_named_zone_only"));
    if (s.stats_only && s.stats_only.every) fact(tr("share_card.summaries"), tr("share_card.hourly_min_mean_max_of_the", { hours: s.stats_only.hours === 168 ? tr("share_card.n7_days") : tr("share_card.n24_hours") }));
    if ((s.credentials || []).length) fact(tr("share_card.wi_fi"), s.credentials.map((c) => c.ssid).join(", ") + tr("share_card.password_shown_only_on_the_page"));
    const hm = s.home;
    if (live && !broken && hm) fact(hm.co_owner ? tr("share_card.co_owner_home") : tr("share_card.home_on_this_link"), this._homeFact(s, hm));
    if (s.link_made && s.link_made.at) {
      fact(tr("share_card.new_link"), tr("share_card.made_when_value_the_links_before", { when: fmtWhen(parseTime(s.link_made.at)).replace(/\.$/, ""), switch: { switch: tr("share_card.from_its_switch"), restore: tr("share_card.after_a_backup_was_restored") }[s.link_made.by] || "" }));
    }
    if (s.status === "revoked" && s.verified !== false) {
      fact(tr("share_card.turning_on"), s.back_on === "same" ? tr("share_card.turns_on_with_the_same_link") : tr("share_card.turns_on_with_a_new_link"));
    }
    if (s.switch) {
      fact(tr("share_card.switch"), tr("share_card.entity_id_in_home_assistant_anyone_who", { entity_id: s.switch.entity_id || tr("share_card.a_switch"), notify: s.switch.notify ? tr("share_card.the_new_link_is_sent_with", { notify: s.switch.notify }) : tr("share_card.the_new_link_is_shown_only") }));
    }
    if (s.edited) fact(tr("share_card.changed"), fmtWhen(parseTime(s.edited)));
    card.appendChild(facts);

    if (paused) {
      const p = s.paused || {};
      card.appendChild(el("div", { class: "warnline", style: "color:var(--p-warn)" }, icon("warn"),
        el("span", { text: tr("share_card.paused_after_a_restore_from_it", { from: p.from ? tr("share_card.from_a_backup_of_when", { when: whenIn(parseTime(p.from)) }) : "" }) },
          el("button", { class: "disc", text: tr("share_card.confirm"), "data-fk": `${s.id}:pzc`, onclick: (ev) => this._confirmPaused([s.id], ev.currentTarget) }))));
    }
    if (live && !broken && s.needs_kit) {
      card.appendChild(el("div", { class: "warnline", style: "color:var(--p-warn)" }, icon("warn"),
        el("span", { text: tr("share_card.this_can_unlock_or_open_something") },
          el("button", { class: "disc", text: tr("share_card.make_a_kit"), "data-fk": `${s.id}:kit`, onclick: () => this._openRecovery() }))));
    }
    if (broken) {
      card.appendChild(el("div", { class: "warnline" }, icon("warn"),
        el("span", { text: live
          ? tr("share_card.this_share_was_changed_outside_home")
          : tr("share_card.this_share_was_changed_outside_home_2") })));
    }

    const acts = el("div", { class: "actions" });
    const fk = (a) => `${s.id}:${a}`;
    const back = s.back || [];
    if (!live && back.length) {
      // Bring an ended share back: the way that fits how it ended comes first.
      const ways = el("div", { class: "ways" });
      if (back.includes("extend")) ways.appendChild(el("button", { class: "btn primary", text: tr("share_card.extend"), "data-fk": fk("extend"), onclick: () => this._extendDialog(s) }));
      if (back.includes("add_opens")) ways.appendChild(el("button", { class: "btn primary", text: tr("share_card.add_opens"), "data-fk": fk("opens"), onclick: () => this._opensDialog(s) }));
      // A turned-off share: the share's own choice comes first (a new link unless the owner chose the same link).
      const turnNew = el("button", { class: back[0] === "turn_on_new_link" ? "btn primary" : "btn", text: tr("share_card.turn_on_with_a_new_link"), "data-fk": fk("onnew"), onclick: () => this._onNewLinkDialog(s) });
      const turnSame = el("button", { class: back[0] === "turn_on_again" ? "btn primary" : "disc", text: tr("share_card.turn_on_again_same_link"), "data-fk": fk("onagain"), onclick: () => this._onAgainDialog(s) });
      for (const w of back) {
        if (w === "turn_on_new_link") ways.appendChild(turnNew);
        if (w === "turn_on_again") ways.appendChild(turnSame);
      }
      if (back.includes("share_again")) ways.appendChild(el("button", { class: back.length && (back[0] === "share_again") ? "btn primary" : "btn", text: tr("share_card.share_again"), "data-fk": fk("again"), onclick: () => this._againDialog(s) }));
      acts.appendChild(ways);
    }
    if (live && !broken && s.link) {
      acts.append(
        el("button", { class: "btn", text: tr("share_card.copy_link"), "data-fk": fk("copy"), onclick: () => this._copy(s.link) }),
        el("button", { class: "btn", text: tr("share_card.show_qr"), "data-fk": fk("qr"), onclick: () => this._showQr(s) }));
      if (navigator.share) acts.appendChild(el("button", { class: "btn", text: tr("share_card.share"), "data-fk": fk("share"), onclick: () => this._nativeShare(s) }));
    }
    if (live && !broken && s.status !== "revoked") {
      acts.appendChild(el("button", { class: "btn", text: tr("share_card.new_link_2"), "data-fk": fk("newlink"), onclick: () => this._confirmNewLink(s) }));
    }
    const pOpen = this._peopleOpen.has(s.id);
    if (live && !broken) {
      acts.appendChild(el("button", { class: "btn", text: tr("share_card.edit"), "data-fk": fk("edit"), onclick: () => this._startEdit(s) }));
      acts.appendChild(el("button", {
        class: "btn", text: pOpen ? tr("share_card.hide_sign_in") : (people.length ? tr("share_card.sign_in_and_people_people_count", { people_count: people.length }) : tr("share_card.sign_in_and_people")),
        "aria-expanded": String(pOpen), "data-fk": fk("ppl"),
        onclick: () => { if (pOpen) this._peopleOpen.delete(s.id); else this._peopleOpen.add(s.id); this._renderShared(); },
      }));
    }
    // push-seam: the share's notifications (push_panel.js, loaded when first opened)
    const nOpen = !!(this._pushOpen && this._pushOpen.has(s.id));
    if (live && !broken && !s.public) {
      acts.appendChild(el("button", { class: "btn", text: nOpen ? tr("share_card.hide_notifications") : tr("share_card.notifications"),
        "aria-expanded": String(nOpen), "data-fk": fk("push"),
        onclick: () => { this._pushOpen = this._pushOpen || new Set(); if (nOpen) this._pushOpen.delete(s.id); else this._pushOpen.add(s.id); this._renderShared(); } }));
    }
    const isOpen = this._open.has(s.id);
    acts.appendChild(el("button", {
      class: "btn", text: isOpen ? tr("share_card.hide_activity") : tr("share_card.activity"), "aria-expanded": String(isOpen), "data-fk": fk("act"),
      onclick: () => this._toggleLedger(s.id),
    }));
    if (s.verified !== false && !(s.home && s.home.co_owner)) {
      acts.appendChild(el("button", { class: "btn", text: tr("share_card.save_as_ready_made"), "data-fk": fk("preset"), onclick: () => this._presetSaveDialog(s) }));
      acts.appendChild(el("button", { class: "btn", text: tr("share_card.turning_on_and_off"), "data-fk": fk("onoff"), onclick: () => this._onOffDialog(s) }));
    }
    if (live) {
      acts.appendChild(el("button", { class: "btn danger", text: tr("share_card.turn_off"), "data-fk": fk("off"), onclick: () => this._confirmRevoke(s) }));
    } else {
      acts.appendChild(el("button", { class: "btn danger", text: tr("share_card.remove"), "data-fk": fk("rm"), onclick: () => this._confirmDelete(s) }));
    }
    card.appendChild(acts);
    if (pOpen && live && !broken) card.appendChild(this._peopleBox(s));
    if (nOpen && live && !broken && !s.public) card.appendChild(this._pushBox(s));   // push-seam
    if (isOpen) card.appendChild(this._ledgerBox(s));
    if (until) this._fillUntil(card);
    return card;
  }

  /** The home holding this share's link, in words, with what the owner can do about it. */
  _homeFact(s, h) {
    const short = (a) => (a && a.length > 24 ? `${a.slice(0, 8)}…${a.slice(-13)}` : a);
    const who = h.name && h.authority ? `${h.name} (${short(h.authority)})`
      : (h.name || h.authority || (h.key_id ? tr("share_card.a_home_key_key_id", { key_id: h.key_id }) : ""));
    const since = h.pinned ? tr("share_card.since_when", { when: fmtWhen(parseTime(h.pinned)).replace(/\.$/, "") }) : "";
    let say;
    if (h.co_owner) {
      const name = h.name && h.authority === h.co_owner ? `${h.name} (${h.co_owner})` : h.co_owner;
      say = tr("share_card.name_key_id_full_control_with_no", { name, key_id: h.key_id ? tr("share_card.connected_since", { since }) : tr("share_card.has_not_connected_yet") });
    } else if (h.key_id) {
      say = tr("share_card.who_since_required", { who, since, required: h.required ? tr("share_card.only_this_home_may_use_the") : tr("share_card.phones_with_the_link_still_work") });
    } else {
      say = h.required ? tr("share_card.not_used_by_a_home_yet") : tr("share_card.not_used_by_a_home_yet_2");
    }
    const out = el("span", { "data-home": s.id }, say);
    if (h.co_owner) return out;
    const fk = (a) => `${s.id}:${a}`;
    const acts = el("span", { class: "chips", style: "margin-top:6px" });
    if (h.key_id && !h.required) {
      acts.appendChild(el("button", { class: "disc", text: tr("share_card.only_this_home_may_use_the_2"), "data-fk": fk("hreq"),
        onclick: () => this._homeSet(s, { required: true }, tr("share_card.only_this_home_may_use_it")) }));
    }
    if (h.required) {
      acts.appendChild(el("button", { class: "disc", text: tr("share_card.let_phones_use_the_link_again"), "data-fk": fk("hopen"),
        onclick: () => this._homeSet(s, { required: false }, tr("share_card.phones_may_use_it_again")) }));
    }
    if (h.key_id) {
      acts.appendChild(el("button", { class: "disc", text: tr("share_card.let_this_home_go"), "data-fk": fk("hgo"),
        onclick: () => this._confirm(tr("share_card.let_who_go", { who }),
          tr("share_card.it_loses_the_link_at_once"),
          tr("share_card.let_it_go"), async () => {
            const r = await this._ws({ type: "xenia/home_set", share_id: s.id, forget: true });
            this._setHome(s.id, r.home);
            this._toast(tr("share_card.the_home_was_let_go"));
            this._renderShared();
          }) }));
    }
    if (acts.childNodes.length) out.append(el("br"), acts);
    return out;
  }

  async _homeSet(s, body, okText) {
    try {
      const r = await this._ws({ type: "xenia/home_set", share_id: s.id, ...body });
      this._setHome(s.id, r.home);
      this._toast(okText);
      this._renderShared();
    } catch (e) {
      this._showError(tr("share_card.could_not_change_it_error", { error: errText(e) }));
    }
  }

  _fillUntil(root) {
    const now = Date.now();
    for (const span of root.querySelectorAll("[data-until]")) {
      const d = new Date(span.dataset.until);
      span.textContent = d.getTime() > now ? tr("share_card.ends_in_left_when", { left: fmtLeft(d.getTime() - now), when: fmtWhen(d) }) : tr("share_card.ended_when", { when: fmtWhen(d) });
    }
  }

  async _copy(link) {
    if (await copyText(link)) this._toast(tr("share_card.link_copied"));
    else this._showError(tr("share_card.could_not_copy_select_the_link"));
  }

  async _nativeShare(s) {
    try {
      await navigator.share({
        title: s.label,
        text: tr("share_card.open_this_on_your_phone_or"),
        url: s.link,
      });
    } catch (e) {
      if (e && e.name !== "AbortError") this._showError(e, tr("share_card.could_not_open_sharing"));
    }
  }

  /* -------- sign-in and people (on a share's card) */
  // push-seam: the notifications box is drawn by push_panel.js, fetched the first time it is opened.
  _pushBox(s) {
    const box = el("div", { class: "ledger", text: tr("people.loading") });
    const url = new URL("push_panel.js" + new URL(import.meta.url).search, import.meta.url).href;
    this._pushMod = this._pushMod || import(url);
    this._pushMod.then((m) => { if (box.isConnected || box.parentNode) box.replaceWith(m.pushBox(this, s)); })
      .catch(() => { this._pushMod = null; box.textContent = tr("people.notifications_could_not_load_reload_the"); });
    return box;
  }

  _peopleBox(s) {
    const box = el("div", { class: "ledger" });
    const fk = (a) => `${s.id}:${a}`;
    const authCb = el("input", { type: "checkbox", checked: !!s.auth, "data-fk": fk("auth"),
      onchange: (ev) => this._setAuth(s, ev.target) });
    box.append(el("label", { class: "check" }, authCb, el("span", { text: tr("people.ask_for_a_code_sign_in") })));
    box.append(el("p", { class: "muted small", text: s.auth
      ? PEOPLE_SAY()
      : tr("people.off_the_link_alone_is_enough", { people_say: PEOPLE_SAY() }) }));

    const people = activePeople(s);
    const ul = el("ul", { class: "plist" });
    if (!people.length) {
      ul.appendChild(el("li", { class: "muted", text: s.auth ? tr("people.nobody_added_yet_nobody_can_get") : tr("people.nobody_added_yet") }));
    }
    for (const p of people) {
      const key = `${s.id}:${p.id}`;
      const bits = [p.sessions ? tr("people.signed_in_on_count", { n: tr("people.n_devices", { n: p.sessions }) }) : tr("people.not_signed_in")];
      if (p.last_seen) bits.push(tr("people.last_seen_when", { when: fmtWhen(parseTime(p.last_seen)) }));
      const who = el("div", { class: "who" }, el("b", { text: p.name }),
        el("span", { class: "muted small" }, tr("people.code"), el("span", { class: "code", text: p.code || "" })),
        el("div", { class: "muted small", text: bits.join(", ") }));
      let side;
      if (this._pendingRm === key) {
        const yes = el("button", { class: "btn danger solid", text: tr("people.remove"), "data-fk": fk(`prmyes:${p.id}`) });
        const no = el("button", { class: "btn", text: tr("people.keep"), "data-fk": fk(`prm:${p.id}`),
          onclick: () => { this._pendingRm = null; this._renderShared(); } });
        yes.addEventListener("click", () => this._removePerson(s, p, yes, no));
        side = el("div", { class: "confirm" },
          el("span", { class: "small", text: tr("people.remove_name_they_are_signed_out", { name: p.name }) }), no, yes);
      } else {
        side = el("button", { class: "btn danger", text: tr("people.remove"), "data-fk": fk(`prm:${p.id}`),
          onclick: () => { this._pendingRm = key; this._renderShared(); } });
      }
      ul.appendChild(el("li", null, who, side));
    }
    box.appendChild(ul);

    const draft = this._pDraft.get(s.id) || { name: "", code: "" };
    const nameIn = el("input", { type: "text", maxlength: "60", value: draft.name, placeholder: tr("people.name_for_example_sam"),
      "aria-label": tr("people.name_of_the_person"), "data-fk": fk("pname"),
      oninput: (ev) => { draft.name = ev.target.value; this._pDraft.set(s.id, draft); } });
    const codeIn = el("input", { type: "text", maxlength: "32", value: draft.code, autocomplete: "off", spellcheck: false,
      placeholder: tr("people.code_optional_made_for_you"), "aria-label": tr("people.their_code_optional"), "data-fk": fk("pcode"),
      oninput: (ev) => { draft.code = ev.target.value; this._pDraft.set(s.id, draft); } });
    const errEl = el("div", { class: "failure", role: "alert", hidden: true });
    const add = el("button", { class: "btn", text: tr("people.add_person"), "data-fk": fk("padd") });
    add.addEventListener("click", () => this._addPerson(s, nameIn, codeIn, errEl, add));
    for (const inp of [nameIn, codeIn]) inp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") add.click(); });
    box.append(el("div", { class: "addrow" }, nameIn, codeIn, add), errEl);
    return box;
  }

  async _setAuth(s, cb) {
    const on = cb.checked;
    cb.disabled = true;
    try {
      const row = await this._ws({ type: "xenia/update", share_id: s.id, auth: on });
      this._toast(on ? tr("people.sign_in_turned_on") : tr("people.sign_in_turned_off"));
      this._putShare(row);
    } catch (e) {
      cb.checked = !on;
      cb.disabled = false;
      this._showError(tr("people.could_not_change_sign_in_error", { error: errText(e) }));
    }
    this._refresh();
  }

  async _addPerson(s, nameIn, codeIn, errEl, btn) {
    const name = nameIn.value.trim();
    const code = codeIn.value.trim();
    const bad = (t, f) => { errEl.textContent = t; errEl.hidden = false; f.focus(); };
    errEl.hidden = true;
    if (!name) return bad(tr("people.type_the_person_s_name_first"), nameIn);
    if (code && (code.length < 6 || code.length > 32)) return bad(tr("people.a_code_needs_6_to_32"), codeIn);
    if (code && activePeople(s).some((p) => p.code === code)) return bad(tr("people.someone_on_this_share_already_has"), codeIn);
    btn.disabled = true;
    btn.textContent = tr("people.adding");
    try {
      const msg = { type: "xenia/person_add", share_id: s.id, name };
      if (code) msg.code = code;
      const row = await this._ws(msg);
      this._pDraft.delete(s.id);
      this._toast(tr("people.name_added", { name }));
      this._putShare(row);
      const again = this._areas.shared.querySelector(`[data-fk="${CSS.escape(`${s.id}:pname`)}"]`);
      if (again) again.focus();
      this._refresh();
    } catch (e) {
      btn.disabled = false;
      btn.textContent = tr("people.add_person");
      bad(tr("people.could_not_add_name_error", { name, error: errText(e) }), nameIn);
    }
  }

  async _removePerson(s, p, yes, no) {
    yes.disabled = true; no.disabled = true;
    yes.textContent = tr("people.removing");
    try {
      const row = await this._ws({ type: "xenia/person_remove", share_id: s.id, person_id: p.id });
      this._pendingRm = null;
      this._toast(tr("people.name_removed_and_signed_out", { name: p.name }));
      this._putShare(row);
    } catch (e) {
      this._pendingRm = null;
      this._renderShared();
      this._showError(tr("people.could_not_remove_name_error", { name: p.name, error: errText(e) }));
    }
    this._refresh();
  }

  /* -------- activity */
  _toggleLedger(id) {
    if (this._open.has(id)) this._open.delete(id);
    else { this._open.add(id); this._loadLedger(id); }
    this._renderShared();
  }

  async _loadLedger(id) {
    if (!this._ledgers.has(id)) this._ledgers.set(id, "loading");
    try {
      // The newest lines of this share, in the Activity tab's words; the tab has the rest.
      const res = await this._ws({ type: "xenia/activity", share_id: id, limit: 10 });
      this._ledgers.set(id, res.entries || []);
    } catch (e) {
      this._ledgers.set(id, { error: errText(e) });
    }
    if (this._open.has(id)) this._renderShared();
  }

  _ledgerBox(s) {
    const box = el("div", { class: "ledger" });
    const rows = this._ledgers.get(s.id);
    if (!rows || rows === "loading") { box.appendChild(el("div", { class: "muted", text: tr("share_log.loading_activity") })); return box; }
    if (rows.error) { box.appendChild(el("div", { class: "failure", text: rows.error })); return box; }
    const all = el("button", { class: "btn seeall", text: tr("share_log.see_all_in_activity"), "data-fk": `${s.id}:actall`,
      onclick: () => this._openActivity({ share: s.id }) });
    if (!rows.length) { box.append(el("div", { class: "muted", text: tr("share_log.no_activity_yet") }), all); return box; }
    const ul = el("ul");
    for (const r of rows) {
      // An entry from xenia/activity says itself, in the Activity tab's words.
      const [say, bad] = [r.say, r.outcome === "refused" || r.outcome === "failed"];
      const when = parseTime(r.time);
      ul.appendChild(el("li", { class: bad ? "bad" : "" }, say, el("span", { class: "t", text: when ? " · " + fmtWhen(when) : "" })));
    }
    box.append(ul, all);
    return box;
  }

  _sayRow(r, s) {
    const nameOf = (eid) => {
      if (!eid) return tr("share_log.a_device");
      const hit = s && s.entities.find((e) => e.entity_id === eid);
      return (hit && hit.name) || friendly(this._hass, eid);
    };
    const from = r.src ? tr("share_log.from_src", { source: r.src }) : "";
    // who = the signed-in person; by = who pressed it in a connected home.
    const who = r.who ? String(r.who) : "";
    const by = r.by ? String(r.by) : "";
    const me = this._info && this._info.authority;
    const hm = s && s.home;
    const home = r.home ? (String(r.home) === me ? tr("share_log.this_home")
      : (hm && hm.name && hm.authority === String(r.home) ? hm.name : String(r.home))) : "";
    const actor = who && by ? `${who} (${by})` : (who || by || (home ? home.charAt(0).toUpperCase() + home.slice(1) : ""));
    switch (r.what) {
      case "open": {   // push-seam: a tapped notification reopens without counting an open
        const via = r.via === "notification" ? tr("share_log.from_a_notification") : "";
        return [actor ? tr("share_log.actor_opened_it_via_from", { actor, via, from }) : `Opened${via}${from}`, false];
      }
      case "stream": return [actor ? tr("share_log.actor_watched_live_from", { actor, from }) : tr("share_log.watching_live_from", { from }), false];
      // intercom-seam: live video, talking, the doorbell
      case "live": return [tr("share_log.actor_started_live_video_of_nameof", { actor: actor || tr("share_log.someone"), name: nameOf(r.entity), talk: r.talk ? tr("share_log.can_talk") : "", from }), false];
      case "live_end": return [tr("share_log.live_video_of_nameof_ended_after", { name: nameOf(r.entity), max: Math.max(0, Math.round((Number(r.seconds) || 0) / 60)), talked: r.talked ? tr("share_log.talked") : "", why: r.why && r.why !== "closed" ? ` (${String(r.why).replace(/_/g, " ")})` : "" }), false];
      case "talk": return [tr("share_log.actor_talked_through_nameof", { actor: actor || tr("share_log.someone"), name: nameOf(r.entity) }), false];
      case "ring": return [tr("share_log.doorbell_rang_at_nameof", { name: nameOf(r.entity) }), false];
      // push-seam: notifications
      case "push_on": return [tr("share_log.actor_turned_notifications_on_from", { actor: actor || tr("share_log.a_device_2"), from }), false];
      case "push_off": {
        const n = Number(r.devices) || 1;
        const dev = who ? `${who}${n > 1 ? tr("share_log.n_devices", { n }) : ""}` : tr("share_log.n_devices_2", { n: n });
        const why = { stopped: tr("share_log.turned_notifications_off"), revoked: tr("share_log.notifications_ended_with_the_share"),
          expired: tr("share_log.notifications_ended_with_the_share"), deleted: tr("share_log.notifications_ended_with_the_share"),
          person_removed: tr("share_log.notifications_ended_removed_from_the_share"), signed_out: tr("share_log.notifications_ended_signed_out"),
          gone: tr("share_log.notifications_ended_the_phone_no_longer"), failing: tr("share_log.notifications_ended_the_phone_could_not"),
          public: tr("share_log.notifications_ended_the_link_is_public"), sign_in: tr("share_log.notifications_ended_the_share_now_asks") }[r.why] || tr("share_log.notifications_ended");
        return [tr("share_log.charat_why_from", { device: dev.charAt(0).toUpperCase() + dev.slice(1), why, from }), false];
      }
      case "push": {
        const kind = { ring: tr("share_log.the_doorbell"), alert: tr("share_log.an_alert"), ends: tr("share_log.access_ends_in_1_hour"), test: tr("share_log.a_test") }[r.kind] || tr("share_log.a_notification");
        const bits = [tr("share_log.notified_count_of_kind", { n: tr("share_log.n_devices_2", { n: Number(r.devices) || 0 }), kind })];
        if (r.failed) bits.push(tr("share_log.failed_not_reached", { failed: r.failed }));
        if (r.limited) bits.push(tr("share_log.limited_held_back_by_the_limit", { limited: r.limited }));
        return [bits.join(", "), !!(r.limited || (r.failed && !r.devices))];
      }
      case "push_rules": return [tr("share_log.alerts_changed_value_set", { n: Number(r.alerts) || 0 }), false];
      // announce-seam: a spoken message (its kind and length, never its words)
      case "announce": {
        const to = (Array.isArray(r.to) ? r.to : []).map(nameOf).join(", ") || tr("share_log.a_speaker");
        const len = r.kind === "voice" ? (r.seconds != null ? `${Math.round(Number(r.seconds))} s` : "") : (r.chars != null ? tr("share_log.n_characters", { n: Number(r.chars) }) : "");
        return [tr("share_log.actor_spoke_on_to_kind_len", { actor: actor || tr("share_log.someone"), to, kind: r.kind === "voice" ? tr("share_log.voice_message") : tr("share_log.typed_message"), length: len ? `, ${len}` : "" }), false];
      }
      case "count": {
        const n = Number(r.times) || 0;
        const what = r.of === "open" ? tr("share_log.n_opens", { n: n }) : r.of === "stream" ? tr("share_log.n_live_views", { n: n })
          : `${tr("share_log.n_refusals", { n: n })}${r.code ? ` (${REFUSED_SAY()[r.code] || r.code})` : ""}`;
        return [tr("share_log.what_since_when", { what, when: fmtWhen(parseTime(r.since)) }), r.of === "refused"];
      }
      case "act": {
        const verb = ACT_VERBS()[r.action] || (r.action ? tr("share_log.asked_for_action_on", { action: String(r.action).replace(/_/g, " ") }) : tr("share_log.asked_to_use"));
        return [`${actor ? `${actor} ${lowerFirst(verb)}` : verb} ${nameOf(r.entity)}`, false];
      }
      case "refused": {
        let t = tr("share_log.refused_actor_refused_say", { actor: actor ? tr("share_log.for_actor", { actor }) : "", reason: REFUSED_SAY()[r.code] || String(r.code || tr("share_log.not_allowed")).replace(/_/g, " ") });
        if (r.entity) t += ` (${nameOf(r.entity)})`;
        return [t + from, true];
      }
      case "failed": return [tr("share_log.nameof_did_not_respond_actor", { name: nameOf(r.entity), actor: actor ? ` (${actor})` : "" }), true];
      case "created": return [tr("share_log.created"), false];
      case "edited": case "updated": return [tr("share_log.changed"), false];
      case "revoked": return [tr("share_log.turned_off"), false];
      case "deleted": return [tr("share_log.removed"), false];
      case "renamed": return [tr("share_log.a_device_was_renamed_old_new", { old: r.old || "?", new: r.new || "?" }), false];
      // the home on the link, and two owners
      case "owner_act": {
        const by2 = r.by ? String(r.by) : (r.how === "automation" ? tr("share_log.an_automation") : tr("share_log.the_owner_s_home"));
        return [`${by2}: ${nameOf(r.entity)} → ${String(r.state || "?").replace(/_/g, " ")}`, false];
      }
      case "home_pinned": return [tr("share_log.home_started_using_the_link", { home: home ? home.charAt(0).toUpperCase() + home.slice(1) : tr("share_log.a_home") }), false];
      case "co_owner_joined": return [home === tr("share_log.this_home") ? tr("share_log.this_home_connected_as_co_owner") : tr("share_log.co_owner_home_home_connected", { home }).replace("  ", " "), false];
      case "home_left": case "co_owner_left": return [tr("share_log.home_disconnected", { home: home ? home.charAt(0).toUpperCase() + home.slice(1) : tr("share_log.the_home") }), false];
      case "co_owner_set": return [tr("share_log.made_home_a_co_owner", { home: home || tr("share_log.a_home_2") }), false];
      case "co_owner_withdrawn": return [tr("share_log.withdrew_co_ownership_from_home", { home: home || tr("share_log.the_home_2") }), false];
      case "home_forgotten": return [tr("share_log.let_home_go", { home: home || tr("share_log.the_home_2") }), false];
      case "home_required": return [tr("share_log.only_the_home_on_the_link"), false];
      case "home_not_required": return [tr("share_log.phones_may_use_the_link_again"), false];
      case "codes_paused": return [tr("share_log.too_many_wrong_codes_signing_in", { until: r.until ? fmtWhen(parseTime(r.until)).replace(/\.$/, "") : tr("share_log.later") }), true];
      case "signed_out": return [tr("share_log.who_was_signed_out_why", { who: r.who || tr("share_log.someone"), why: r.why ? ` (${r.why})` : "" }), true];
      case "over_budget": return [tr("share_log.this_month_s_activity_is_full", { n_left_out: r.n_left_out || tr("share_log.some") }), true];
      default: {
        const t = String(r.what || tr("share_log.something_happened")).replace(/_/g, " ");
        return [actor ? `${actor}: ${t}` : t.charAt(0).toUpperCase() + t.slice(1), false];
      }
    }
  }

  /* ========================================================== Activity tab */
  /** Open the Activity tab with a filter (from a share's card: that share). */
  _openActivity(f) {
    const a = this._act;
    a.f = { groups: new Set(), share: "", person: "", from: "", to: "", q: "", ...(f || {}) };
    if (!(a.f.groups instanceof Set)) a.f.groups = new Set(a.f.groups || []);
    this._actSyncInputs();
    a.entries = [];
    a.cursor = null;
    this._setTab("activity");
    window.scrollTo(0, 0);
  }

  _buildActivity() {
    const area = this._areas.activity;
    const a = this._act;
    const fk = (k) => `act:${k}`;
    // Head: title, the chain check, export
    this._actBadge = el("button", { class: "pill muted", "data-fk": fk("verify"), text: tr("activity.checking"),
      title: tr("activity.check_the_history_chain_again"), onclick: () => this._actVerify(true) });
    this._actExportBtn = el("button", { class: "btn", text: tr("activity.export_csv"), "data-fk": fk("csv"), onclick: () => this._actExport() });
    const head = el("div", { class: "ahead" }, el("h2", { class: "sect", text: tr("activity.activity") }), this._actBadge, this._actExportBtn);
    this._actVerifyNote = el("div", { class: "warnbox", role: "alert", hidden: true });
    // Needs attention
    this._actAtt = el("div", { class: "card att", hidden: true, "aria-label": tr("activity.needs_attention") });
    // Filters
    this._actChips = el("div", { class: "chips", role: "group", "aria-label": tr("activity.kinds_of_activity") });
    this._actShare = el("select", { "data-fk": fk("share"), onchange: (ev) => {
      a.f.share = ev.target.value;
      if (a.f.person && !this._actPeople().some((p) => p.id === a.f.person)) a.f.person = "";
      this._actFillSelects();
      this._actLoad(true);
    } });
    this._actPerson = el("select", { "data-fk": fk("person"), onchange: (ev) => { a.f.person = ev.target.value; this._actLoad(true); } });
    this._actFrom = el("input", { type: "date", "data-fk": fk("from"), onchange: (ev) => { a.f.from = ev.target.value; this._actLoad(true); } });
    this._actTo = el("input", { type: "date", "data-fk": fk("to"), onchange: (ev) => { a.f.to = ev.target.value; this._actLoad(true); } });
    this._actQ = el("input", { type: "search", placeholder: tr("activity.search_for_example_sam_or_front"), "data-fk": fk("q"),
      "aria-label": tr("activity.search_activity"), maxlength: "200",
      oninput: (ev) => {
        a.f.q = ev.target.value;
        clearTimeout(this._actQT);
        this._actQT = setTimeout(() => this._actLoad(true), 350);
      },
      onkeydown: (ev) => { if (ev.key === "Enter") { clearTimeout(this._actQT); this._actLoad(true); } } });
    this._actClear = el("button", { class: "btn", text: tr("activity.clear_filters"), "data-fk": fk("clear"), hidden: true,
      onclick: () => this._openActivity({}) });
    const lab = (text, ctl) => el("label", null, text, ctl);
    const filt = el("div", { class: "card afilt" }, this._actChips,
      el("div", { class: "grid" }, lab(tr("activity.share"), this._actShare), lab(tr("activity.person"), this._actPerson),
        lab(tr("activity.from"), this._actFrom), lab(tr("activity.to"), this._actTo)),
      el("div", { class: "srch" }, this._actQ, this._actClear));
    // The timeline
    this._actList = el("div", { "aria-live": "polite" });
    this._actStatus = el("span", { class: "muted small", role: "status" });
    this._actMore = el("button", { class: "btn", text: tr("activity.load_older"), "data-fk": fk("more"), hidden: true,
      onclick: () => this._actLoad(false) });
    const more = el("div", { class: "amore" }, this._actMore, this._actStatus);
    // Keeping activity
    this._actKeep = el("select", { id: "act-keep", "data-fk": fk("keep"), onchange: (ev) => this._actSetKeep(ev.target) },
      ...RETENTION().map(([v, t]) => el("option", { value: String(v), text: t })));
    this._actDisk = el("p", { class: "muted small" });
    const ret = el("div", { class: "card aret" },
      el("h3", { text: tr("activity.keeping_activity") }),
      el("label", { class: "field", for: "act-keep", text: tr("activity.keep_activity_for") }), this._actKeep, this._actDisk,
      el("p", { class: "muted small", text: tr("activity.older_months_are_removed_as_whole") }));
    area.append(head, this._actVerifyNote, this._actAtt, filt, this._actList, more, ret);
    this._actFillChips();
    this._actSyncInputs();
  }

  _actPeople() {
    const out = [];
    for (const s of (this._info && this._info.shares) || []) {
      if (this._act.f.share && s.id !== this._act.f.share) continue;
      for (const p of s.people || []) out.push({ id: p.id, name: p.name, share: s.label, removed: !!p.removed });
    }
    return out.sort((x, y) => x.name.localeCompare(y.name));
  }

  _actFillChips() {
    const a = this._act;
    const groups = a.groups || [["signin", tr("activity.sign_ins")], ["actions", tr("activity.actions")], ["refused", tr("activity.refused_and_lockouts")],
      ["live", tr("activity.live_and_talk")], ["announce", tr("activity.announcements")], ["notify", tr("activity.notifications")], ["alerts", tr("activity.alerts")],
      ["owner", tr("activity.owner_changes")], ["links", tr("activity.links_between_homes")], ["other", tr("activity.other")]];
    const all = el("button", { class: "chip", text: tr("activity.all"), "aria-pressed": String(!a.f.groups.size), "data-fk": "act:g:all",
      onclick: () => { a.f.groups.clear(); this._actFillChips(); this._actLoad(true); } });
    this._actChips.replaceChildren(all, ...groups.map(([g, label]) => el("button", {
      class: "chip", text: label, "aria-pressed": String(a.f.groups.has(g)), "data-fk": `act:g:${g}`,
      onclick: () => {
        if (a.f.groups.has(g)) a.f.groups.delete(g); else a.f.groups.add(g);
        this._actFillChips();
        this._actLoad(true);
      },
    })));
  }

  _actFillSelects() {
    const a = this._act;
    const shares = ((this._info && this._info.shares) || []).slice().sort((x, y) => x.label.localeCompare(y.label));
    if (a.f.share && !shares.some((s) => s.id === a.f.share)) shares.push({ id: a.f.share, label: tr("activity.a_removed_share") });
    this._actShare.replaceChildren(el("option", { value: "", text: tr("activity.all_shares") }),
      ...shares.map((s) => el("option", { value: s.id, text: s.label })));
    this._actShare.value = a.f.share;
    const people = this._actPeople();
    this._actPerson.replaceChildren(el("option", { value: "", text: tr("activity.everyone") }),
      ...people.map((p) => el("option", { value: p.id,
        text: `${p.name}${a.f.share ? "" : ` (${p.share})`}${p.removed ? tr("activity.removed") : ""}` })));
    this._actPerson.value = a.f.person;
  }

  _actSyncInputs() {
    if (!this._actQ) return;
    const f = this._act.f;
    this._actFillChips();
    this._actFillSelects();
    this._actFrom.value = f.from;
    this._actTo.value = f.to;
    this._actQ.value = f.q;
  }

  _actFiltered() {
    const f = this._act.f;
    return !!(f.groups.size || f.share || f.person || f.from || f.to || f.q.trim());
  }

  /** The filter as the server takes it (websocket message fields, or CSV query). */
  _actParams() {
    const f = this._act.f;
    const out = {};
    if (f.groups.size) out.groups = [...f.groups];
    if (f.share) out.share_id = f.share;
    if (f.person) out.person_id = f.person;
    // Dates are the browser's days: from its midnight, to the next midnight after "To".
    const day = (v, plus) => { const [y, m, d] = v.split("-").map(Number); return new Date(y, m - 1, d + plus).getTime() / 1000; };
    if (/^\d{4}-\d{2}-\d{2}$/.test(f.from)) out.start = day(f.from, 0);
    if (/^\d{4}-\d{2}-\d{2}$/.test(f.to)) out.end = day(f.to, 1);
    if (f.q.trim()) out.q = f.q.trim();
    return out;
  }

  _actShow() {
    const a = this._act;
    this._actFillSelects();
    this._actLoad(true);
    this._actLoadAttention();
    if (!a.loaded) {
      a.loaded = true;
      this._actVerify(false);
      this._actLoadSettings();
    }
  }

  async _actLoad(reset) {
    const a = this._act;
    const seq = ++a.seq;
    if (reset) { a.entries = []; a.cursor = null; a.more = false; a.reached = null; }
    a.busy = true;
    a.error = null;
    this._actClear.hidden = !this._actFiltered();
    this._actRender();
    try {
      // A narrow filter may find nothing in one call's lines: look a little further before showing "nothing".
      let found = 0;
      for (let i = 0; i < 6; i++) {
        const msg = { type: "xenia/activity", limit: 50, ...this._actParams() };
        if (a.cursor) msg.before = a.cursor;
        const res = await this._ws(msg);
        if (seq !== a.seq) return;
        if (res.groups && !a.groups) { a.groups = res.groups.map((g) => [g.id, g.label]); this._actFillChips(); }
        a.entries.push(...(res.entries || []));
        a.cursor = res.cursor || null;
        a.more = !!res.more;
        a.reached = res.reached || a.reached;
        found += (res.entries || []).length;
        if (found || !a.more) break;
      }
    } catch (e) {
      if (seq !== a.seq) return;
      a.error = errText(e);
    }
    a.busy = false;
    this._actRender();
  }

  _actRender() {
    const a = this._act;
    const kids = [];
    if (a.error) kids.push(el("div", { class: "failure", role: "alert", text: tr("activity.could_not_read_activity_error", { error: a.error }) }));
    let day = null, ul = null;
    const today = new Date();
    const yest = new Date(); yest.setDate(today.getDate() - 1);
    for (const e of a.entries) {
      const t = parseTime(e.time);
      const key = t ? t.toDateString() : "?";
      if (key !== day) {
        day = key;
        const name = !t ? tr("activity.unknown_time") : sameDay(t, today) ? tr("activity.today") : sameDay(t, yest) ? tr("activity.yesterday")
          : t.toLocaleDateString(I18N.locale, { weekday: "long", day: "numeric", month: "long",
            ...(t.getFullYear() !== today.getFullYear() ? { year: "numeric" } : {}) });
        ul = el("ul", { class: "alist", "aria-label": name });
        kids.push(el("h3", { class: "aday", text: name }), ul);
      }
      ul.appendChild(el("li", null, this._actRow(e)));
    }
    if (!a.entries.length && !a.busy && !a.error) {
      kids.push(el("div", { class: "card empty" }, el("p", { text: this._actFiltered()
        ? (a.more ? tr("activity.nothing_found_yet_load_older_to") : tr("activity.no_activity_matches_this_filter"))
        : tr("activity.no_activity_yet_opens_sign_ins") })));
    }
    this._actList.replaceChildren(...kids);
    this._actMore.hidden = !a.more || a.busy;
    const back = a.reached && parseTime(a.reached);
    this._actStatus.textContent = a.busy ? tr("activity.loading")
      : a.more && back ? tr("activity.looked_back_to_tolocaledatestring", { date: back.toLocaleDateString(I18N.locale, { day: "numeric", month: "short", year: "numeric" }) }) : "";
  }

  _actRow(e) {
    const t = parseTime(e.time);
    const meta = [];
    if (e.share && e.share.label && !String(e.say || "").includes(e.share.label)) meta.push(e.share.label);
    else if (e.share && !e.share.label) meta.push(tr("activity.a_removed_share_2"));
    if (ACT_SOURCES()[e.source]) meta.push(ACT_SOURCES()[e.source]);
    const outcome = ACT_OUTCOMES()[e.outcome] ? e.outcome : "info";
    return el("button", { class: `arow ${outcome}`, "data-fk": `act:row:${e.pos}`, onclick: () => this._actDetails(e),
      "aria-label": tr("activity.t_say_details", { time: t ? fmtClock(t) : "", say: e.say }) },
      el("span", { class: "at", text: t ? fmtClock(t) : "" }),
      el("span", { class: "dot", "aria-hidden": "true" }),
      el("span", { class: "txt" }, el("span", { class: "say", text: e.say || String(e.kind || "") }),
        meta.length ? el("span", { class: "meta", text: meta.join(" · ") }) : null),
      icon("chev", "chev"));
  }

  _actDetails(e) {
    const t = parseTime(e.time);
    const groups = new Map(this._act.groups || []);
    const facts = el("dl", { class: "facts" });
    const add = (k, v) => { if (v !== null && v !== undefined && v !== "") facts.append(el("dt", { text: k }), el("dd", { text: String(v) })); };
    add(tr("activity.when"), t ? t.toLocaleString(I18N.locale, { dateStyle: "full", timeStyle: "medium" }) : e.time);
    add(tr("activity.what"), groups.get(e.group) || e.group);
    add(tr("activity.share"), e.share ? (e.share.label || tr("activity.a_removed_share")) : null);
    add(tr("activity.person"), e.person && e.person.name);
    add(tr("activity.pressed_by"), e.by);
    add(tr("activity.device"), e.device && `${e.device.name} (${e.device.entity_id})`);
    add(tr("activity.home"), e.home && (e.home.name || e.home.authority));
    add(tr("activity.source"), ACT_SOURCES()[e.source] ? ACT_SOURCES()[e.source].replace(/^./, (c) => c.toUpperCase()) : e.source);
    add(tr("activity.outcome"), ACT_OUTCOMES()[e.outcome] || e.outcome);
    add(tr("activity.reason"), e.reason);
    const raw = el("dl", { class: "facts raw" });
    for (const [k, v] of Object.entries(e.raw || {}).sort(([x], [y]) => x.localeCompare(y))) {
      raw.append(el("dt", { text: k }), el("dd", { text: typeof v === "string" ? v : JSON.stringify(v) }));
    }
    const close = el("button", { class: "btn primary", text: tr("activity.close"), onclick: () => this._closeDialog() });
    const acts = el("div", { class: "actions" });
    if (e.share && e.share.id && this._act.f.share !== e.share.id) {
      acts.appendChild(el("button", { class: "btn", text: tr("activity.only_this_share"), onclick: () => { this._closeDialog(); this._openActivity({ share: e.share.id }); } }));
    }
    if (e.person && e.person.id && this._act.f.person !== e.person.id) {
      acts.appendChild(el("button", { class: "btn", text: tr("activity.only_name", { name: e.person.name }), onclick: () => { this._closeDialog(); this._openActivity({ person: e.person.id }); } }));
    }
    acts.appendChild(close);
    this._openDialog(el("div", { class: "dialog sheet", role: "dialog", "aria-modal": "true", "aria-labelledby": "act-say" },
      el("h3", { id: "act-say", text: e.say }), facts,
      el("details", null, el("summary", { class: "small", text: tr("activity.everything_in_this_line") }), raw,
        el("p", { class: "muted small", text: tr("activity.line_raw_of_the_history_at", { line: e.raw && e.raw.n, pos: e.pos }) })),
      acts), close);
  }

  /* -------- the chain check */
  async _actVerify(full) {
    const a = this._act;
    const b = this._actBadge;
    const seq = (this._actVSeq = (this._actVSeq || 0) + 1);
    b.className = "pill muted";
    b.textContent = tr("activity.checking");
    this._actVerifyNote.hidden = true;
    try {
      let res = null;
      for (let i = 0; i < 400; i++) {
        res = await this._ws({ type: "xenia/activity/verify", full: !!(full && i === 0) });
        if (seq !== this._actVSeq) return;
        if (res.state !== "checking") break;
        b.textContent = tr("activity.checking_round", { percent: Math.round((res.done || 0) * 100) });
      }
      a.verify = res;
      if (res.state === "intact" || res.state === "empty") {
        b.className = "pill ok";
        b.textContent = tr("activity.verified");
        b.title = res.state === "empty" ? tr("activity.no_history_yet") : tr("activity.says_check_again", { says: res.says });
        b.setAttribute("aria-label", tr("activity.verified_state_check_again", { state: res.state === "empty" ? tr("activity.no_history_yet_2") : res.says }));
      } else if (res.state === "broken") {
        const w = res.where || {};
        const at = parseTime(w.at);
        b.className = "pill err";
        b.textContent = tr("activity.not_verified");
        b.removeAttribute("aria-label");
        b.title = tr("activity.check_again");
        this._actVerifyNote.replaceChildren(
          el("b", { text: tr("activity.the_history_chain_is_broken") }),
          el("p", { text: tr("activity.at_line_line_of_file_at", { line: w.line, file: w.file, at: at ? `, ${at.toLocaleString(I18N.locale)}` : "", n: w.n ? tr("activity.line_n_of_the_history", { n: w.n }) : "", why: w.why }) }),
          el("p", { class: "muted small", text: tr("activity.something_changed_removed_or_added_lines") }));
        this._actVerifyNote.hidden = false;
      } else {
        b.className = "pill warn";
        b.textContent = tr("activity.not_checked_yet");
      }
    } catch (e) {
      if (seq !== this._actVSeq) return;
      b.className = "pill warn";
      b.textContent = tr("activity.could_not_check");
      b.title = errText(e);
    }
  }

  /* -------- needs attention */
  async _actLoadAttention() {
    try {
      this._act.attention = await this._ws({ type: "xenia/activity/attention" });
    } catch (e) {
      this._act.attention = null;
    }
    this._actRenderAttention();
  }

  _actRenderAttention() {
    const att = this._act.attention;
    const box = this._actAtt;
    if (!att || !(att.items || []).length) { box.hidden = true; box.replaceChildren(); return; }
    const labels = att.labels || {};
    const sum = Object.entries(att.counts || {}).filter(([, n]) => n > 0)
      .map(([k, n]) => `${(labels[k] || k).replace(/^./, (c) => c.toLowerCase())}: ${n}`);
    const ul = el("ul");
    const FIRST = 5;
    const items = this._actAttAll ? att.items : att.items.slice(0, FIRST);
    for (const it of items) {
      const t = parseTime(it.time);
      const show = el("button", { class: "btn", text: tr("activity.show"), "data-fk": `act:att:show:${it.id}`,
        onclick: () => this._openActivity({ share: (it.share && it.share.id) || "",
          groups: new Set([{ lockouts: "refused", refusals: "refused", home_proofs: "refused", rekeys: "links", alerts: "alerts" }[it.kind] || "other"].concat(it.kind === "rekeys" ? ["owner"] : [])) }) });
      const dis = el("button", { class: "btn", text: tr("activity.dismiss"), "data-fk": `act:att:dis:${it.id}`,
        "aria-label": tr("activity.dismiss_say", { say: it.say }), onclick: () => this._actDismiss(it, dis) });
      ul.appendChild(el("li", null,
        el("div", { class: "txt" }, el("div", { text: it.say }),
          el("div", { class: "muted small", text: t ? (it.count > 1 ? tr("activity.last_when", { when: fmtWhen(t) }) : fmtWhen(t)) : "" })),
        el("div", { class: "btns" }, show, dis)));
    }
    const rest = att.items.length - FIRST + (att.more || 0);
    const toggle = att.items.length > FIRST ? el("button", { class: "btn", "data-fk": "act:att:all",
      "aria-expanded": String(!!this._actAttAll),
      text: this._actAttAll ? tr("activity.show_fewer") : tr("activity.show_rest_more", { rest }),
      onclick: () => { this._actAttAll = !this._actAttAll; this._actRenderAttention(); } }) : null;
    box.replaceChildren(
      el("h3", { text: tr("activity.needs_attention") }),
      el("div", { class: "muted small", text: tr("activity.last_days_days_join", { days: att.days || 7, summary: sum.join(", ") }) }), ul,
      ...(toggle ? [el("div", { class: "actions" }, toggle)] : []));
    box.hidden = false;
  }

  async _actDismiss(it, btn) {
    btn.disabled = true;
    try {
      await this._ws({ type: "xenia/activity/dismiss", item: it.id });
      const att = this._act.attention;
      att.items = att.items.filter((x) => x.id !== it.id);
      if (att.counts && att.counts[it.kind] !== undefined) att.counts[it.kind] -= it.count;
      this._actRenderAttention();
      this._toast(tr("activity.dismissed"));
    } catch (e) {
      btn.disabled = false;
      this._showError(tr("activity.could_not_dismiss_error", { error: errText(e) }));
    }
  }

  /* -------- retention */
  async _actLoadSettings(msg) {
    try {
      const res = await this._ws({ type: "xenia/activity/settings", ...(msg || {}) });
      this._act.settings = res;
      this._actKeep.value = String(res.retention);
      const mb = (res.bytes || 0) / 1048576;
      const size = mb >= 1 ? tr("activity.tofixed_mb", { mb: mb.toFixed(1) }) : tr("activity.max_kb", { max: Math.max(1, Math.round((res.bytes || 0) / 1024)) });
      const from = res.oldest ? new Date(`${res.oldest}-01T12:00:00`).toLocaleDateString(I18N.locale, { month: "long", year: "numeric" }) : null;
      this._actDisk.textContent = res.files
        ? tr("activity.on_disk_size_in_count_from", { size, n: tr("activity.n_month_files", { n: res.files }), from: from ? tr("activity.from_from", { from }) : "" })
        : tr("activity.on_disk_nothing_yet");
      return res;
    } catch (e) {
      this._actDisk.textContent = tr("activity.could_not_read_the_setting_error", { error: errText(e) });
      return null;
    }
  }

  _actSetKeep(sel) {
    const v = Number(sel.value);
    const cur = this._act.settings || {};
    const months = (n) => { const d = new Date(); d.setDate(1); d.setMonth(d.getMonth() - (n - 1)); return d; };
    const cut = v ? months(v) : null;
    const oldest = cur.oldest ? new Date(`${cur.oldest}-01T12:00:00`) : null;
    const apply = async () => {
      sel.disabled = true;
      const res = await this._actLoadSettings({ retention: v });
      sel.disabled = false;
      if (res) {
        this._toast(res.pruned ? tr("activity.kept_v_removed_through_pruned", { kept: v ? tr("activity.v_months", { n: v }) : tr("activity.forever"), pruned: res.pruned }) : tr("activity.saved"));
        this._actLoad(true);
        this._actVerify(false);
      }
    };
    if (cut && oldest && oldest < cut) {
      const name = cut.toLocaleDateString(I18N.locale, { month: "long", year: "numeric" });
      sel.value = String(cur.retention);
      this._confirm(tr("activity.remove_activity_before_name", { name }),
        tr("activity.whole_months_older_than_that_are"),
        tr("activity.remove"), async () => { sel.value = String(v); await apply(); });
      return;
    }
    apply();
  }

  /* -------- CSV */
  async _actExport() {
    const btn = this._actExportBtn;
    btn.disabled = true;
    const was = btn.textContent;
    btn.textContent = tr("activity.exporting");
    try {
      const p = this._actParams();
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries(p)) q.set(k, Array.isArray(v) ? v.join(",") : String(v));
      const res = await this._hass.fetchWithAuth(`/api/xenia-activity.csv?${q.toString()}`);
      if (!res.ok) {
        let say = tr("activity.http_status", { status: res.status });
        try { say = (await res.json()).say || say; } catch (_) { /* not JSON */ }
        throw new Error(say);
      }
      const cd = res.headers.get("Content-Disposition") || "";
      const m = /filename="([^"]+)"/.exec(cd);
      const url = URL.createObjectURL(await res.blob());
      const a = el("a", { href: url, download: m ? m[1] : "xenia-activity.csv" });
      this.shadowRoot.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      this._toast(tr("activity.exported"));
    } catch (e) {
      this._toast(tr("activity.could_not_export_error", { error: errText(e) }));
    } finally {
      btn.disabled = false;
      btn.textContent = was;
    }
  }

  /* -------- revoke / delete */
  _confirmRevoke(s) {
    this._confirm(
      tr("manage.turn_off_label", { label: s.label }),
      tr("manage.the_link_stops_working_right_away"),
      tr("manage.turn_off"),
      async () => {
        await this._ws({ type: "xenia/revoke", share_id: s.id });
        this._toast(tr("manage.share_turned_off"));
      });
  }

  _confirmDelete(s) {
    this._confirm(tr("manage.remove_label", { label: s.label }), tr("manage.it_disappears_from_this_list_its"), tr("manage.remove"),
      async () => {
        await this._ws({ type: "xenia/delete", share_id: s.id });
        this._open.delete(s.id);
        this._ledgers.delete(s.id);
        this._toast(tr("manage.share_removed"));
      });
  }

  _confirm(title, body, okText, action) {
    const ok = el("button", { class: "btn danger solid", text: okText });
    const cancel = el("button", { class: "btn", text: tr("manage.cancel"), onclick: () => this._closeDialog() });
    ok.addEventListener("click", async () => {
      ok.disabled = true; cancel.disabled = true;
      try {
        await action();
        this._closeDialog();
      } catch (e) {
        this._closeDialog();
        this._showError(e, tr("manage.could_not_oktext", { action: lowerFirst(okText) }));
      }
      this._refresh();
    });
    this._openDialog(el("div", { class: "dialog", role: "dialog", "aria-modal": "true" },
      el("h3", { text: title }), el("p", { class: "muted", text: body }),
      el("div", { class: "actions" }, cancel, ok)), cancel);
  }

  /** A small form in a dialog: `fields` are nodes; `run` returns true when done. */
  _formDialog(title, say, fields, okText, run, danger) {
    const ok = el("button", { class: danger ? "btn danger solid" : "btn primary", text: okText });
    const cancel = el("button", { class: "btn", text: tr("manage.cancel"), onclick: () => this._closeDialog() });
    const errEl = el("div", { class: "failure", role: "alert", hidden: true });
    ok.addEventListener("click", async () => {
      ok.disabled = true; cancel.disabled = true; errEl.hidden = true;
      try {
        if (await run() !== false) this._closeDialog();
      } catch (e) {
        errEl.textContent = errText(e);
        errEl.hidden = false;
      }
      ok.disabled = false; cancel.disabled = false;
    });
    const kids = [el("h3", { text: title })];
    if (say) kids.push(el("p", { class: "muted small", text: say }));
    this._openDialog(el("div", { class: "dialog", role: "dialog", "aria-modal": "true" }, ...kids, ...fields, errEl,
      el("div", { class: "actions" }, cancel, ok)), fields.find((f) => f && f.tagName === "INPUT") || ok);
  }

  _durPicker(list, pick) {
    const st = { k: pick };
    const box = el("div", { class: "chips", role: "group", "aria-label": tr("manage.how_long") });
    const paint = () => box.replaceChildren(...list.map(([k, name]) => el("button", { class: "chip", text: name,
      "aria-pressed": String(st.k === k), onclick: () => { st.k = k; paint(); } })));
    paint();
    st.box = box;
    st.msg = () => {
      const d = list.find(([k]) => k === st.k);
      if (!d) return {};
      if (d[0] === "forever") return { no_end: true };
      return typeof d[2] === "number" ? { hours: d[2] } : {};
    };
    return st;
  }

  _extendDialog(s) {
    const d = this._durPicker(AGAIN_DURS().filter(([k]) => k !== "same"), "24h");
    this._formDialog(tr("manage.extend_label", { label: s.label }),
      tr("manage.the_same_link_works_again_until"),
      [el("label", { class: "field", text: tr("manage.until") }), d.box], tr("manage.extend"), async () => {
        const row = await this._ws({ type: "xenia/extend", share_id: s.id, ...d.msg() });
        this._putShare(row);
        this._toast(tr("manage.extended_the_same_link_works_again"));
      });
  }

  _opensDialog(s) {
    const inp = el("input", { type: "number", min: "1", step: "1", inputmode: "numeric", value: String(s.max_uses || 1), "aria-label": tr("manage.more_opens") });
    this._formDialog(tr("manage.add_opens_to_label", { label: s.label }),
      tr("manage.it_was_opened_count_its_limit", { n: tr("manage.n_times", { n: s.uses || 0 }) }),
      [el("label", { class: "field", text: tr("manage.more_opens") }), inp], tr("manage.add_opens"), async () => {
        const n = Number(inp.value);
        if (!Number.isInteger(n) || n < 1) throw new Error(tr("manage.type_how_many_more_opens_1"));
        const row = await this._ws({ type: "xenia/extend", share_id: s.id, add_opens: n });
        this._putShare(row);
        this._toast(tr("manage.added_count", { n: tr("manage.n_opens", { n: n }) }));
      });
  }

  _againDialog(s) {
    const name = el("input", { type: "text", maxlength: "80", value: s.label, "aria-label": tr("manage.name") });
    const d = this._durPicker(AGAIN_DURS().filter(([k]) => k !== "same" || s.until), s.until ? "same" : "forever");
    const people = activePeople(s);
    const who = people.length ? tr("manage.count_copied_with_their_codes_they", { n: tr("manage.n_people_are", { n: people.length }) }) : "";
    this._formDialog(tr("manage.share_label_again", { label: s.label }),
      tr("manage.a_new_share_with_the_same", { who }),
      [el("label", { class: "field", text: tr("manage.name") }), name, el("label", { class: "field", text: tr("manage.how_long") }), d.box], tr("manage.share_again"), async () => {
        const msg = { type: "xenia/share_again", share_id: s.id, ...d.msg() };
        if (name.value.trim() && name.value.trim() !== s.label) msg.label = name.value.trim();
        const row = await this._ws(msg);
        this._afterNewShare(row, tr("manage.a_new_link_is_ready_the"));
      });
  }

  _onAgainDialog(s) {
    this._formDialog(tr("manage.turn_label_on_again", { label: s.label }),
      tr("manage.the_old_link_works_again_anyone"),
      [el("p", { class: "small", text: tr("manage.people_keep_their_codes_and_a") })],
      tr("manage.turn_on_again"), async () => {
        const row = await this._ws({ type: "xenia/turn_on_again", share_id: s.id, sure: true });
        this._putShare(row);
        this._toast(row.status === "active" ? tr("manage.turned_on_again") : tr("manage.turned_on_again_it_has_ended"));
      }, true);
  }

  /** Turn on with a new link: the same share, on, under a new link. The old link never works again. */
  _onNewLinkDialog(s) {
    const people = activePeople(s);
    const bits = [];
    if (people.length) bits.push(tr("manage.count_their_code_and_signs_in", { n: tr("manage.n_people_keep", { n: people.length }) }));
    if (s.home && s.home.key_id) bits.push(tr("manage.name_needs_the_new_link_pasted", { name: s.home.name || tr("manage.the_home_on_the_link") }));
    this._formDialog(tr("manage.turn_label_on_with_a_new", { label: s.label }),
      tr("manage.the_same_share_with_its_settings"),
      bits.length ? [el("p", { class: "small", text: bits.join(" ") })] : [],
      tr("manage.turn_on_with_a_new_link"), async () => {
        const row = await this._ws({ type: "xenia/turn_on_new_link", share_id: s.id });
        this._newLinkReady(row, row.status === "active" ? tr("manage.on_with_a_new_link_the") : tr("manage.on_with_a_new_link_it"));
      });
  }

  /** New link on a share that is on: everyone on the old link is shut out at once. */
  _confirmNewLink(s) {
    this._confirm(tr("manage.anyone_using_the_old_link_will"),
      tr("manage.label_stays_on_with_the_same", { label: s.label }),
      tr("manage.make_a_new_link"), async () => {
        const row = await this._ws({ type: "xenia/new_link", share_id: s.id, sure: true });
        this._newLinkReady(row, tr("manage.a_new_link_is_ready_the_2"));
      });
  }

  _newLinkReady(row, note) {
    this._putShare(row);
    this._cardOpen.add(row.id);
    this._renderShared();
    this._toast(note);
    // After the asking dialog has closed: the new link and its QR code, here only.
    if (row.link) setTimeout(() => this._showQr(row), 0);
  }

  /** "When this share is turned back on" and "Show a switch for this share". */
  async _onOffDialog(s) {
    const st = { back: s.back_on === "same" ? "same" : "new", sw: !!s.switch, notify: (s.switch && s.switch.notify) || "" };
    const coOwned = !!(s.home && s.home.co_owner);
    const chips = el("div", { class: "chips", role: "group", "aria-label": tr("manage.when_this_share_is_turned_back") });
    const paint = () => chips.replaceChildren(...[["new", tr("manage.a_new_link_recommended")], ["same", tr("manage.the_same_link")]].map(([k, name]) =>
      el("button", { class: "chip", text: name, "aria-pressed": String(st.back === k), "data-fk": `${s.id}:back:${k}`, onclick: () => { st.back = k; paint(); } })));
    paint();
    let services = [];
    try { services = (await this._ws({ type: "xenia/notify_services" })).services || []; } catch (e) { services = []; }
    const sel = el("select", { "aria-label": tr("manage.send_the_new_link_with") },
      el("option", { value: "", text: tr("manage.nobody_show_it_only_in_this") }),
      ...services.map((n) => el("option", { value: n, text: n })));
    sel.value = services.includes(st.notify) ? st.notify : "";
    const box = el("input", { type: "checkbox", "data-fk": `${s.id}:swbox` });
    box.checked = st.sw;
    const swName = /\bshare$/i.test(s.label) ? s.label : tr("manage.label_share", { label: s.label });
    const swFields = coOwned ? [el("p", { class: "muted small", text: tr("manage.a_co_owner_share_has_no") })] : [
      el("label", { class: "check" }, box, el("span", { text: tr("manage.show_a_switch_for_this_share", { name: swName }) })),
      el("p", { class: "muted small", text: tr("manage.for_a_dashboard_or_an_automation") }),
      el("label", { class: "field", text: tr("manage.send_the_new_link_with") }), sel];
    this._formDialog(tr("manage.turning_label_on_and_off", { label: s.label }), null,
      [el("label", { class: "field", text: tr("manage.when_this_share_is_turned_back") }), chips,
        el("p", { class: "muted small", text: tr("manage.a_new_link_means_anyone_who") }),
        ...swFields],
      tr("manage.save"), async () => {
        const msg = { type: "xenia/share_options", share_id: s.id, back_on: st.back };
        if (!coOwned) { msg.switch = box.checked; msg.switch_notify = box.checked ? (sel.value || null) : null; }
        const row = await this._ws(msg);
        this._putShare(row);
        this._renderShared();
        this._toast(row.switch ? tr("manage.saved_the_switch_is_entity_id", { entity_id: row.switch.entity_id || tr("manage.in_home_assistant") }) : tr("manage.saved"));
      });
  }

  /** A share made from another (Share again, a ready-made share): show it like a new one. */
  _afterNewShare(row, note) {
    this._form = this._freshForm();
    this._presetUse = null;
    const left = row.left_out || [];
    this._showDone(row, false);
    this._setTab("new");
    const bits = [note];
    if (left.length) bits.push(tr("manage.left_out_no_longer_in_home", { left: left.join(", ") }));
    if ((row.new_codes || []).length) bits.push(tr("manage.new_codes_for_join", { names: row.new_codes.join(", ") }));
    if (bits.filter(Boolean).length) this._toast(bits.filter(Boolean).join(" "));
  }

  _presetSaveDialog(s) {
    const list = this._presets || [];
    const name = el("input", { type: "text", maxlength: "80", value: s.label, "aria-label": tr("manage.name_of_the_ready_made_share"),
      placeholder: tr("manage.guest_room") });
    const sel = el("select", { "aria-label": tr("manage.save_as") },
      el("option", { value: "", text: tr("manage.a_new_ready_made_share") }),
      ...list.map((p) => el("option", { value: p.id, text: tr("manage.replace_name", { name: p.name }) })));
    this._formDialog(tr("manage.save_as_ready_made"),
      tr("manage.next_time_pick_it_type_a"),
      [el("label", { class: "field", text: tr("manage.name") }), name, list.length ? el("label", { class: "field", text: tr("manage.save_as") }) : null,
        list.length ? sel : null].filter(Boolean), tr("manage.save"), async () => {
        const msg = { type: "xenia/preset_save", share_id: s.id, name: name.value.trim() };
        if (!msg.name) throw new Error(tr("manage.give_it_a_name_for_example"));
        if (sel.value) msg.replace = sel.value;
        const r = await this._ws(msg);
        this._presets = r.presets;
        this._paintPresets();
        this._toast(tr("manage.saved_name_as_ready_made", { name: r.preset.name }));
      });
  }

  /* -------- ready-made shares, at the top of New share */
  async _loadPresets() {
    try {
      this._presets = (await this._ws({ type: "xenia/presets" })).presets;
    } catch (e) {
      this._presets = [];
    }
    this._paintPresets();
  }

  _presetSummary(p) {
    const n = (p.entities || []).length;
    const ctl = (p.entities || []).filter((e) => e.access === "control").length;
    const names = (p.entities || []).map((e) => e.name);
    const what = names.length > 3 ? `${names.slice(0, 3).join(", ")} +${names.length - 3}` : names.join(", ");
    const bits = [what || tr("presets.n_devices", { n: n }), ctl ? (ctl === n ? tr("presets.can_control") : tr("presets.controls_ctl_of_n", { c: ctl, n })) : tr("presets.see_only"), durText(p)];
    if (p.auth) bits.push(tr("presets.asks_for_a_code"));
    if (p.public) bits.push(tr("presets.is_public"));
    if ((p.wifi || []).length) bits.push(tr("presets.wi_fi_join", { wifi: p.wifi.join(", ") }));
    return bits.join(" · ");
  }

  _paintPresets() {
    const box = this._presetBox;
    if (!box) return;
    const list = this._presets || [];
    box.hidden = !list.length || !!this._form.editId;
    if (box.hidden) return;
    const rows = list.map((p) => {
      const using = this._presetUse === p.id;
      const row = el("div", { class: "preset" },
        el("div", { class: "txt" }, el("b", { text: p.name }), el("span", { class: "muted small", text: this._presetSummary(p) })),
        using ? null : el("button", { class: "btn primary", text: tr("presets.use"), "data-fk": `preset:${p.id}:use`,
          onclick: () => { this._presetUse = p.id; this._paintPresets(); const i = box.querySelector("input"); if (i) i.focus(); } }),
        el("button", { class: "btn", text: tr("presets.edit"), "data-fk": `preset:${p.id}:edit`, onclick: () => this._presetEditDialog(p) }),
        el("button", { class: "btn danger", text: tr("presets.delete"), "data-fk": `preset:${p.id}:rm`,
          onclick: () => this._confirm(tr("presets.delete_the_ready_made_share_name", { name: p.name }), tr("presets.shares_already_made_from_it_stay"), tr("presets.delete"),
            async () => { this._presets = (await this._ws({ type: "xenia/preset_delete", preset_id: p.id })).presets; this._paintPresets(); this._toast(tr("presets.deleted")); }) }));
      if (using) {
        const inp = el("input", { type: "text", maxlength: "60", "aria-label": p.auth ? tr("presets.name_of_the_person_it_is") : tr("presets.name_for_this_share"),
          placeholder: p.auth ? tr("presets.who_is_it_for_for_example") : tr("presets.for_example_name_this_weekend", { name: p.name }) });
        const err = el("div", { class: "failure", role: "alert", hidden: true });
        const go = el("button", { class: "btn primary", text: tr("presets.share"), onclick: async () => {
          const nm = inp.value.trim();
          if (!nm) { err.textContent = p.auth ? tr("presets.type_the_name_of_the_person") : tr("presets.type_a_name"); err.hidden = false; inp.focus(); return; }
          go.disabled = true; go.textContent = tr("presets.sharing");
          try {
            const r = await this._ws({ type: "xenia/preset_use", preset_id: p.id, name: nm });
            this._afterNewShare(r, "");
          } catch (e) {
            err.textContent = tr("presets.could_not_share_it_error", { error: errText(e) });
            err.hidden = false;
            go.disabled = false; go.textContent = tr("presets.share");
          }
        } });
        inp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") go.click(); });
        row.appendChild(el("div", { class: "use" }, inp, go,
          el("button", { class: "btn", text: tr("presets.cancel"), onclick: () => { this._presetUse = null; this._paintPresets(); } }), err));
      }
      return row;
    });
    box.replaceChildren(el("div", { class: "step", text: tr("presets.ready_made_shares") }),
      el("p", { class: "muted small", text: tr("presets.pick_one_type_a_name_share") }),
      ...rows);
  }

  _presetEditDialog(p) {
    const name = el("input", { type: "text", maxlength: "80", value: p.name, "aria-label": tr("presets.name") });
    const list = PRESET_DURS();
    const cur = p.no_end ? "forever" : (list.find(([, , h]) => h === p.hours) || [null])[0];
    if (!cur) list.unshift(["keep", tr("presets.keep_duration", { duration: durText(p) }), undefined]);
    const d = this._durPicker(list, cur || "keep");
    this._formDialog(tr("presets.edit_name", { name: p.name }),
      tr("presets.to_change_what_it_shares_make"),
      [el("label", { class: "field", text: tr("presets.name") }), name, el("label", { class: "field", text: tr("presets.shares_made_from_it_last") }), d.box],
      tr("presets.save"), async () => {
        const msg = { type: "xenia/preset_update", preset_id: p.id, ...d.msg() };
        if (name.value.trim() !== p.name) msg.name = name.value.trim();
        const r = await this._ws(msg);
        this._presets = r.presets;
        this._paintPresets();
        this._toast(tr("presets.saved"));
      });
  }

  _showQr(s) {
    let qr;
    try {
      qr = qrSvg(s.link, 300);
    } catch (e) {
      this._showError(tr("presets.this_link_is_too_long_for"));
      return;
    }
    const close = el("button", { class: "btn primary", text: tr("presets.done"), onclick: () => this._closeDialog() });
    const acts = el("div", { class: "actions" },
      el("button", { class: "btn", text: tr("presets.copy_link"), onclick: () => this._copy(s.link) }), close);
    this._openDialog(el("div", { class: "dialog", role: "dialog", "aria-modal": "true" },
      el("h3", { text: s.label }),
      el("p", { class: "muted small", text: tr("presets.point_a_phone_camera_at_this") }),
      (s.address || {}).mode === "internal" ? null : this._reachNote(),
      el("div", { class: "qr" }, qr),
      el("div", { class: "linktxt", text: s.link }),
      acts), close);
  }

  _openDialog(dialog, focusEl) {
    this._closeDialog();
    this._returnFocus = this.shadowRoot.activeElement;
    this._dialog = el("div", { class: "overlay", onclick: (ev) => { if (ev.target === this._dialog) this._closeDialog(); } }, dialog);
    this.shadowRoot.appendChild(this._dialog);
    if (focusEl) focusEl.focus();
  }

  _closeDialog() {
    if (!this._dialog) return;
    this._dialog.remove();
    this._dialog = null;
    const back = this._returnFocus;
    this._returnFocus = null;
    if (back && back.isConnected) back.focus();
  }

  /* ===================================================== New share / edit */
  _freshForm() {
    return {
      editId: null, orig: null, label: "", mode: "pick", dashIdx: -1, viewIdx: -1, source: null,
      layoutTouched: false, selected: new Map(), search: "", dur: "tonight", maxUses: "",
      auth: false, people: [], pName: "", pCode: "", busy: false, result: null, edited: false,
      public: false, every: 0, watchers: "", perMin: "", quiet: false,
      hist: "none", hFrom: "", hTo: "",
      // limits
      clamp: new Map(),     // entity id -> {key: [low, high]} as typed
      confirm: new Set(),   // entity ids that ask for the code again
      limOpen: new Set(),   // entity ids whose Limits are open
      winEdits: new Map(),  // person id (already on the share) -> windows
      winOpen: new Set(),   // people whose When is open ("p:<id>" or "n:<index>")
      scope: "", statsHours: 24, opensOn: null, creds: [], moreOpen: false,
      addrMode: "auto", addrUrl: "",   // the link's address
      co: "", origCo: "",   // co-owner home (authority), as typed / as saved
      aqFrom: "", aqTo: "",   // announce-seam: no spoken messages between these times
    };
  }

  /** A form prefilled from a share row, for editing it. */
  _editForm(s, home) {
    const f = this._freshForm();
    f.editId = s.id;
    f.orig = s;
    f.label = s.label || "";
    for (const e of s.entities || []) f.selected.set(e.entity_id, accessOf(e.access));
    if (s.source && s.source.view !== undefined && s.layout && s.layout.length) {
      f.mode = "dash";
      f.source = s.source;
    } else {
      f.mode = "pick";
    }
    f.dur = "keep";
    f.maxUses = s.max_uses ? String(s.max_uses) : "";
    f.auth = !!s.auth;
    const lim = s.limits || {};
    f.public = !!s.public;
    f.every = lim.every || 0;
    f.watchers = lim.watchers ? String(lim.watchers) : "";
    f.perMin = lim.per_minute ? String(lim.per_minute) : "";
    f.quiet = !!lim.quiet;
    if (typeof lim.announce_quiet === "string") [f.aqFrom, f.aqTo] = lim.announce_quiet.split("-");   // announce-seam
    const h = s.history || {};
    if (h.hours) f.hist = h.hours;
    else if (h.from && h.to) { f.hist = "period"; f.hFrom = toLocalInput(h.from); f.hTo = toLocalInput(h.to); }
    for (const e of s.entities || []) {
      if (e.clamp && Object.keys(e.clamp).length) {
        const m = {};
        for (const [k, r] of Object.entries(e.clamp)) m[k] = [String(r[0]), String(r[1])];
        f.clamp.set(e.entity_id, m);
      }
      if (e.confirm) f.confirm.add(e.entity_id);
    }
    for (const p of activePeople(s)) f.winEdits.set(p.id, copyWins(p.windows));
    f.scope = s.presence === "zone" ? "presence" : (s.stats_only && s.stats_only.every ? "stats" : "");
    if (s.stats_only && s.stats_only.hours) f.statsHours = s.stats_only.hours;
    if (s.opens_on && s.opens_on.entity_id) f.opensOn = { entity_id: s.opens_on.entity_id, state: String(s.opens_on.state || "") };
    f.creds = (s.credentials || []).map((c) => ({ id: c.id, ssid: c.ssid || "", security: c.security || "WPA",
      saved: c.security || "WPA", secret: "", label: c.label }));
    f.co = f.origCo = (home && home.co_owner) || "";
    f.addrMode = (s.address && s.address.mode) || "auto";
    f.addrUrl = (s.address && s.address.url) || "";
    f.moreOpen = !!(f.scope || f.opensOn || f.creds.length || f.co || f.addrMode !== "auto");
    return f;
  }

  async _startEdit(s) {
    this._form = this._editForm(s, s.home);
    this._newBuilt = false;
    this._syncNewTab();
    this._setTab("new");
    this._areas.new.scrollIntoView({ block: "start" });
  }

  _resetForm(tab) {
    this._form = this._freshForm();
    this._newBuilt = false;
    this._syncNewTab();
    if (tab) this._setTab(tab); else this._renderNew();
  }

  _renderNew() {
    const area = this._areas.new;
    if (!area || area.hidden) return;
    if (this._newBuilt) return;    // built once; parts update themselves
    this._newBuilt = true;
    this._live.clear();
    const f = this._form;
    this._syncNewTab();
    if (f.result) { area.replaceChildren(this._resultView(f.result, f.edited)); return; }
    const editing = !!f.editId;

    this._extNote = this._reachNote();
    this._presetBox = editing ? null : el("div", { class: "card", hidden: true });
    if (this._presetBox) { if (this._presets === null) this._loadPresets(); else this._paintPresets(); }

    const head = editing
      ? el("div", { class: "card" },
        el("h2", { class: "sect", text: tr("form.editing_label", { label: f.orig.label }) }),
        el("p", { class: "muted small", text: SAME_LINK() }))
      : null;

    // 1. name
    this._labelIn = el("input", {
      type: "text", maxlength: "80", id: "label", value: f.label, placeholder: tr("form.babysitter_tonight"),
      oninput: (ev) => { f.label = ev.target.value; },
    });
    const name = el("div", { class: "card" },
      el("div", { class: "step", text: tr("form.n1_name_it") }),
      el("label", { class: "field", for: "label", text: tr("form.name_it_so_you_recognise_it") }), this._labelIn,
      el("p", { class: "muted small", text: LINK_SAY() }));

    // 2. what
    this._modeSeg = el("div", { class: "seg big", role: "group", "aria-label": tr("form.how_to_choose") },
      el("button", { "data-mode": "pick", text: tr("form.pick_devices"), onclick: () => this._setMode("pick") }),
      el("button", { "data-mode": "dash", text: tr("form.from_a_dashboard"), onclick: () => this._setMode("dash") }));
    this._whatBody = el("div");
    this._countEl = el("div", { class: "count" });
    const what = el("div", { class: "card" },
      el("div", { class: "step", text: tr("form.n2_what_to_share") }), this._modeSeg, this._whatBody, this._countEl);

    // 3. how long
    this._durChips = el("div", { class: "chips", role: "group", "aria-label": tr("form.how_long") });
    this._maxIn = el("input", { type: "number", min: "1", step: "1", id: "maxuses", inputmode: "numeric", placeholder: tr("form.no_limit"), value: f.maxUses,
      oninput: (ev) => { f.maxUses = ev.target.value; } });
    const maxWrap = el("div", null,
      el("label", { class: "field", for: "maxuses", text: tr("form.limit_how_many_times_it_can") }),
      el("div", { class: "row2" }, this._maxIn, el("span", { class: "muted small", text: editing
        ? tr("form.each_time_the_link_is_opened", { n: tr("form.n_times", { n: f.orig.uses || 0 }) })
        : tr("form.each_time_the_link_is_opened_2") })));
    const when = el("div", { class: "card" },
      el("div", { class: "step", text: tr("form.n3_how_long") }), this._durChips, maxWrap);

    // 4. sign-in
    this._authCb = el("input", { type: "checkbox", id: "auth", checked: f.auth,
      onchange: (ev) => { f.auth = ev.target.checked; this._syncAuth(); } });
    this._fPeopleList = el("ul", { class: "plist" });
    this._pNameIn = el("input", { type: "text", maxlength: "60", value: f.pName, placeholder: tr("form.name_for_example_sam"),
      "aria-label": tr("form.name_of_the_person"), oninput: (ev) => { f.pName = ev.target.value; } });
    this._pCodeIn = el("input", { type: "text", maxlength: "32", value: f.pCode, autocomplete: "off", spellcheck: false,
      placeholder: tr("form.code_optional_made_for_you"), "aria-label": tr("form.their_code_optional"), oninput: (ev) => { f.pCode = ev.target.value; } });
    for (const inp of [this._pNameIn, this._pCodeIn]) inp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") this._addFormPerson(); });
    this._pErr = el("div", { class: "failure", role: "alert", hidden: true });
    this._peopleWrap = el("div", null,
      el("label", { class: "field", text: tr("form.people") }),
      this._fPeopleList,
      el("div", { class: "addrow" }, this._pNameIn, this._pCodeIn,
        el("button", { class: "btn", text: tr("form.add_person"), onclick: () => this._addFormPerson() })),
      this._pErr);
    const signin = el("div", { class: "card" },
      el("div", { class: "step", text: tr("form.n4_sign_in") }),
      el("label", { class: "check", for: "auth" }, this._authCb, el("span", { text: tr("form.ask_for_a_code_sign_in") })),
      el("p", { class: "muted small", text: tr("form.off_anyone_with_the_link_can", { people_say: PEOPLE_SAY() }) }),
      this._peopleWrap);

    // 5. public link and load
    this._pubCb = el("input", { type: "checkbox", id: "public", checked: f.public,
      onchange: (ev) => { this._setPublic(ev.target.checked); } });
    this._everyChips = el("div", { class: "chips", role: "group", "aria-label": tr("form.how_often_it_updates") });
    this._watchIn = el("input", { type: "number", min: "1", step: "1", id: "watchers", inputmode: "numeric", placeholder: tr("form.no_limit"), value: f.watchers,
      oninput: (ev) => { f.watchers = ev.target.value; } });
    this._perMinIn = el("input", { type: "number", min: "5", step: "1", id: "permin", inputmode: "numeric", placeholder: "240", value: f.perMin,
      oninput: (ev) => { f.perMin = ev.target.value; } });
    this._quietCb = el("input", { type: "checkbox", id: "quiet", checked: f.quiet,
      onchange: (ev) => { f.quiet = ev.target.checked; } });
    this._pubNote = el("p", { class: "muted small" });
    const load = el("div", { class: "card" },
      el("div", { class: "step", text: tr("form.n5_public_link_and_load") }),
      el("label", { class: "check", for: "public" }, this._pubCb, el("span", { text: tr("form.public_link_for_posting_anywhere") })),
      this._pubNote,
      el("label", { class: "field", text: tr("form.how_often_it_updates") }), this._everyChips,
      el("p", { class: "muted small", text: tr("form.slower_updates_mean_less_work_for") }),
      el("label", { class: "field", for: "watchers", text: tr("form.most_people_watching_at_once") }), this._watchIn,
      el("label", { class: "field", for: "permin", text: tr("form.most_requests_per_minute_from_one") }), this._perMinIn,
      el("label", { class: "check", for: "quiet" }, this._quietCb, el("span", { text: tr("form.count_opens_per_hour_instead_of") })));
    // announce-seam: quiet hours for spoken messages, shown when a speaker can announce
    this._aqFromIn = el("input", { type: "time", id: "aqfrom", value: f.aqFrom, oninput: (ev) => { f.aqFrom = ev.target.value; } });
    this._aqToIn = el("input", { type: "time", id: "aqto", value: f.aqTo, oninput: (ev) => { f.aqTo = ev.target.value; } });
    this._aqWrap = el("div", { hidden: ![...f.selected.values()].includes("announce") },
      el("label", { class: "field", for: "aqfrom", text: tr("form.no_spoken_messages_from") }), this._aqFromIn,
      el("label", { class: "field", for: "aqto", text: tr("form.until") }), this._aqToIn,
      el("p", { class: "muted small", text: tr("form.for_example_22_00_until_07") }));
    load.appendChild(this._aqWrap);

    // 6. history
    this._histChips = el("div", { class: "chips", role: "group", "aria-label": tr("form.history") });
    this._hFromIn = el("input", { type: "datetime-local", id: "hfrom", value: f.hFrom, oninput: (ev) => { f.hFrom = ev.target.value; } });
    this._hToIn = el("input", { type: "datetime-local", id: "hto", value: f.hTo, oninput: (ev) => { f.hTo = ev.target.value; } });
    this._hPeriod = el("div", null,
      el("label", { class: "field", for: "hfrom", text: tr("form.from") }), this._hFromIn,
      el("label", { class: "field", for: "hto", text: tr("form.to_time") }), this._hToIn);
    const hist = el("div", { class: "card" },
      el("div", { class: "step", text: tr("form.n6_history") }),
      el("p", { class: "muted small", text: tr("form.let_them_look_back_at_what") }),
      this._histChips, this._hPeriod);
    this._histCard = hist;

    // 7. more options: share-level limits, collapsed until opened
    const more = this._buildMore();

    this._createBtn = el("button", { class: "btn primary", text: editing ? tr("form.save_changes") : tr("form.create_share"), onclick: () => this._save() });
    this._formErr = el("div", { class: "failure", role: "alert", hidden: true });
    const foot = el("div", { class: "footer" }, this._createBtn,
      editing ? el("button", { class: "btn", text: tr("form.cancel"), onclick: () => this._resetForm("shared") }) : null,
      this._formErr);

    this._signinCard = signin;
    area.replaceChildren(...[this._extNote, this._presetBox, head, name, what, when, signin, load, hist, more, foot].filter(Boolean));
    this._rows = new Map();
    // A co-owner home rules out the parts below; each says so instead of silently changing.
    this._coNotes = [when, signin, load].map((card) => {
      const n = el("p", { class: "muted small", hidden: true, text: CO_WHY() });
      card.insertBefore(n, card.children[1]);
      return n;
    });
    this._renderDurations();
    this._syncHistory();
    this._syncAuth();
    this._syncPublic();
    this._syncMore();
    this._syncCo();
    this._setMode(f.mode, true);
  }

  /** A co-owner home: everything at control, no end, no count, no codes, no conditions, no limits. */
  _syncCo() {
    const f = this._form;
    const co = !!f.co.trim();
    if (co) {
      for (const eid of f.selected.keys()) f.selected.set(eid, "control");
      if (f.auth) { f.auth = false; this._syncAuth(); }
      if (f.public) { f.public = false; this._syncPublic(); }
      f.maxUses = "";
      this._maxIn.value = "";
      f.opensOn = null;
      if (f.scope) { f.scope = ""; this._syncHistory(); this._setMode(f.mode, true); }
    }
    this._renderDurations();
    this._maxIn.disabled = co;
    this._authCb.disabled = co;
    this._pubCb.disabled = co;
    for (const n of this._coNotes || []) n.hidden = !co;
    for (const b of this._scopeSeg.querySelectorAll("button")) b.disabled = co;
    this._syncMore();
    this._syncAllRows();
    this._updateCount();
  }

  /* -------- more options: what kind of share, opens on, Wi-Fi */
  _buildMore() {
    const f = this._form;
    this._moreSum = el("span", { class: "muted small" });
    this._moreBtn = el("button", { class: "btn", "aria-expanded": String(!!f.moreOpen),
      onclick: () => { f.moreOpen = !f.moreOpen; this._syncMore(); } });
    // a. what kind of share
    this._scopeSeg = el("div", { class: "seg big", role: "group", "aria-label": tr("form.what_kind_of_share") },
      ...SCOPES().map(([k, name]) => el("button", { "data-scope": k, text: name, onclick: () => this._setScope(k) })));
    this._scopeSay = el("p", { class: "muted small" });
    this._statsChips = el("div", { class: "chips", role: "group", "aria-label": tr("form.summaries_of") });
    const kind = el("div", null,
      el("h3", { text: tr("form.what_kind_of_share") }), this._scopeSeg, this._scopeSay, this._statsChips);
    // b. opens only when
    this._openCb = el("input", { type: "checkbox", id: "openson", onchange: (ev) => this._setOpensOn(ev.target.checked) });
    this._openSel = el("select", { id: "openson-ent", "aria-label": tr("form.device_it_opens_on"),
      onchange: (ev) => this._pickOpensOn(ev.target.value) });
    const ids = Object.keys(this._hass.states).filter((eid) => !NOT_A_CONDITION.has(domainOf(eid)))
      .sort((a, b) => friendly(this._hass, a).localeCompare(friendly(this._hass, b)));
    if (f.opensOn && !ids.includes(f.opensOn.entity_id)) ids.unshift(f.opensOn.entity_id);
    for (const eid of ids) this._openSel.appendChild(el("option", { value: eid, text: `${friendly(this._hass, eid)} (${eid})` }));
    this._openList = el("datalist", { id: "openson-states" });
    this._openState = el("input", { type: "text", id: "openson-state", maxlength: "60", list: "openson-states",
      "aria-label": tr("form.state_it_opens_on"), placeholder: "on",
      oninput: (ev) => { if (f.opensOn) f.opensOn.state = ev.target.value; this._moreSummary(); } });
    this._openFields = el("div", { class: "row2" },
      el("div", null, el("label", { class: "field", for: "openson-ent", text: tr("form.device") }), this._openSel),
      el("div", null, el("label", { class: "field", for: "openson-state", text: tr("form.is") }), this._openState, this._openList));
    this._openBox = el("div", { class: "sub" },
      el("h3", { text: tr("form.opens_only_on_an_event") }),
      el("label", { class: "check", for: "openson" }, this._openCb,
        el("span", { text: tr("form.control_only_while_one_of_my") })),
      el("p", { class: "muted small", text: tr("form.for_example_the_water_valve_only") }),
      this._openFields);
    // c. Wi-Fi
    this._credList = el("div");
    this._credAdd = el("button", { class: "btn", text: tr("form.add_a_wi_fi_network"), onclick: () => {
      f.creds.push({ ssid: "", security: "WPA", secret: "" });
      this._paintCreds();
      const ins = this._credList.querySelectorAll("input[type=text]");
      if (ins.length) ins[ins.length - 1].focus();
    } });
    this._credBox = el("div", { class: "sub" },
      el("h3", { text: tr("form.wi_fi") }),
      el("p", { class: "muted small", text: tr("form.the_page_shows_the_network_s") }),
      this._credList, el("div", { class: "actions" }, this._credAdd));
    // d. co-owner home
    this._coIn = el("input", { type: "text", id: "coowner", maxlength: "100", value: f.co, autocomplete: "off", spellcheck: false,
      placeholder: tr("form.abcd_wxyz_32_letters_and_digits"), oninput: (ev) => { f.co = ev.target.value; this._syncCo(); } });
    this._coBox = el("div", { class: "sub" },
      el("h3", { text: tr("form.co_owner_home") }),
      el("p", { class: "muted small", text: CO_SAY() }),
      el("label", { class: "field", for: "coowner", text: tr("form.the_other_home_s_name_for") }),
      this._coIn);
    // e. the link's address
    this._addrSel = el("select", { id: "addrmode", "aria-label": tr("form.address_in_the_link"),
      onchange: (ev) => { f.addrMode = ev.target.value; this._syncAddr(); } },
      ...ADDRESS_CHOICES().map(([k, name]) => el("option", { value: k, text: name })));
    this._addrSel.value = f.addrMode;
    this._addrIn = el("input", { type: "url", id: "addrurl", maxlength: "200", value: f.addrUrl, autocomplete: "off", spellcheck: false,
      placeholder: "https://home.example.com", oninput: (ev) => { f.addrUrl = ev.target.value; this._addrCheck.textContent = ""; } });
    this._addrSay = el("p", { class: "muted small" });
    this._addrCheck = el("p", { class: "small", role: "status" });
    this._addrCheckBtn = el("button", { class: "btn", text: tr("form.check_it"), onclick: () => this._checkAddr() });
    this._addrUrlRow = el("div", null, el("label", { class: "field", for: "addrurl", text: tr("form.your_https_address") }),
      el("div", { class: "addrow" }, this._addrIn, this._addrCheckBtn), this._addrCheck);
    this._addrBox = el("div", { class: "sub" }, el("h3", { text: tr("form.address_in_the_link") }),
      el("label", { class: "field", for: "addrmode", text: tr("form.which_address_the_link_and_qr") }), this._addrSel,
      this._addrSay, this._addrUrlRow);
    this._moreBody = el("div", null, kind, this._openBox, this._credBox, this._coBox, this._addrBox);
    this._syncAddr();
    this._paintCreds();
    return el("div", { class: "card" },
      el("div", { class: "step", text: tr("form.n7_more_options") }),
      el("div", { class: "row2 morehead" }, this._moreSum, this._moreBtn),
      this._moreBody);
  }

  _syncMore() {
    const f = this._form;
    if (!this._moreBody) return;
    this._moreBody.hidden = !f.moreOpen;
    this._moreBtn.setAttribute("aria-expanded", String(!!f.moreOpen));
    this._moreBtn.textContent = f.moreOpen ? tr("form.hide") : tr("form.show");
    for (const b of this._scopeSeg.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.scope === f.scope));
    this._scopeSay.textContent = f.scope === "presence"
      ? tr("form.people_and_trackers_only_as_home")
      : f.scope === "stats"
        ? tr("form.sensors_with_numbers_only_as_hourly")
        : tr("form.devices_as_they_are_with_the");
    this._statsChips.hidden = f.scope !== "stats";
    this._statsChips.replaceChildren(...STATS_CHOICES().map(([h, name]) => el("button", {
      class: "chip", text: name, "aria-pressed": String(f.statsHours === h),
      onclick: () => { f.statsHours = h; this._syncMore(); },
    })));
    // Opening on an event needs something to control: not for public or see-only kinds.
    this._openBox.hidden = !!f.scope || f.public || !!f.co.trim();
    this._openCb.checked = !!f.opensOn;
    this._openFields.hidden = !f.opensOn;
    if (f.opensOn) {
      if (this._openSel.value !== f.opensOn.entity_id) this._openSel.value = f.opensOn.entity_id;
      if (this._openState.value !== f.opensOn.state) this._openState.value = f.opensOn.state;
      this._fillStateHints(f.opensOn.entity_id);
    }
    this._credBox.hidden = f.public;
    this._moreSummary();
  }

  _moreSummary() {
    const f = this._form;
    if (!this._moreSum) return;
    const bits = [];
    if (f.scope === "presence") bits.push(tr("form.presence_only"));
    if (f.scope === "stats") bits.push(tr("form.summaries_of_the_statshours", { hours: f.statsHours === 168 ? tr("form.last_7_days") : tr("form.last_24_hours") }));
    if (f.opensOn && !f.scope && !f.public) bits.push(tr("form.opens_while_name_is_state", { name: friendly(this._hass, f.opensOn.entity_id), state: f.opensOn.state || "…" }));
    const nets = f.creds.filter((c) => c.ssid.trim()).map((c) => c.ssid.trim());
    if (nets.length && !f.public) bits.push(tr("form.wi_fi_join", { nets: nets.join(", ") }));
    if (f.co.trim()) bits.push(tr("form.co_owner_trim", { home: f.co.trim() }));
    if (f.addrMode && f.addrMode !== "auto") bits.push(tr("form.link_address_value", { address: (ADDRESS_CHOICES().find(([k]) => k === f.addrMode) || [0, ""])[1] }));
    this._moreSum.textContent = bits.length ? bits.join(" · ") : tr("form.presence_or_summaries_only_opening_on");
  }

  _syncAddr() {
    const f = this._form;
    if (!this._addrSel) return;
    this._addrSay.textContent = ADDRESS_SAY()[f.addrMode] || "";
    this._addrUrlRow.hidden = f.addrMode !== "custom";
    this._moreSummary();
  }

  /** The address part of a create or update message, or {error}. */
  _formAddress() {
    const f = this._form;
    if (f.addrMode !== "custom") return { address: f.addrMode === "auto" ? null : { mode: f.addrMode } };
    const u = f.addrUrl.trim();
    if (!/^https:\/\/[^/?#@\s]+\/?$/i.test(u)) return { error: tr("form.type_your_own_address_as_https") };
    return { address: { mode: "custom", url: u } };
  }

  async _checkAddr() {
    const f = this._form;
    const fa = this._formAddress();
    if (fa.error) { this._addrCheck.textContent = fa.error; return; }
    this._addrCheckBtn.disabled = true;
    this._addrCheck.textContent = tr("form.checking_from_this_home");
    try {
      const r = await this._ws({ type: "xenia/reach", url: f.addrUrl.trim(), force: true });
      this._addrCheck.textContent = r.state === "ok" ? tr("form.it_answers_over_https_with_a") : r.say;
    } catch (e) {
      this._addrCheck.textContent = errText(e);
    } finally {
      this._addrCheckBtn.disabled = false;
    }
  }

  _fillStateHints(eid) {
    const st = this._hass.states[eid];
    const hints = new Set(STATE_HINTS[domainOf(eid)] || []);
    if (st && st.state) hints.add(st.state);
    this._openList.replaceChildren(...[...hints].map((h) => el("option", { value: h })));
  }

  _setOpensOn(on) {
    const f = this._form;
    if (on && !f.opensOn) {
      const ids = [...this._openSel.options].map((o) => o.value);
      const eid = ids.find((x) => domainOf(x) === "binary_sensor") || ids[0];
      if (!eid) { this._openCb.checked = false; return; }
      f.opensOn = { entity_id: eid, state: (STATE_HINTS[domainOf(eid)] || [""])[0] };
    } else if (!on) {
      f.opensOn = null;
    }
    this._syncMore();
    if (on) this._openSel.focus();
  }

  _pickOpensOn(eid) {
    const f = this._form;
    if (!f.opensOn) return;
    const was = STATE_HINTS[domainOf(f.opensOn.entity_id)] || [];
    f.opensOn.entity_id = eid;
    if (!f.opensOn.state || was.includes(f.opensOn.state)) f.opensOn.state = (STATE_HINTS[domainOf(eid)] || [""])[0];
    this._syncMore();
  }

  /** Presence only / summaries only: take off what does not fit, everything see only, no history. */
  _setScope(sc) {
    const f = this._form;
    if (f.scope === sc) return;
    f.scope = sc;
    if (sc) {
      const off = [];
      for (const eid of [...f.selected.keys()]) {
        if (this._allowed(eid)) f.selected.set(eid, "view");
        else { f.selected.delete(eid); off.push(friendly(this._hass, eid)); }
      }
      f.hist = "none";
      f.opensOn = null;
      if (off.length) this._toast(tr("form.taken_off_they_don_t_fit", { names: off.slice(0, 3).join(", "), more: off.length > 3 ? tr("form.length_more", { n: off.length - 3 }) : "" }));
    }
    this._syncMore();
    this._syncHistory();
    this._setMode(f.mode, true);
  }

  /** May this entity be picked for the kind of share chosen? */
  _allowed(eid) {
    const f = this._form;
    if (!f.scope) return true;
    if (!SCOPE_DOMAINS[f.scope].has(domainOf(eid))) return false;
    if (f.scope !== "stats") return true;
    const st = this._hass.states[eid];
    if (!st) return false;
    const a = st.attributes || {};
    return (st.state !== "" && Number.isFinite(Number(st.state))) || !!a.state_class || !!a.unit_of_measurement;
  }

  _paintCreds() {
    const f = this._form;
    const rows = f.creds.map((c, i) => {
      const ssid = el("input", { type: "text", maxlength: "32", value: c.ssid, placeholder: tr("form.network_name"),
        "aria-label": tr("form.wi_fi_network_name"), oninput: (ev) => { c.ssid = ev.target.value; this._moreSummary(); } });
      const sec = el("select", { "aria-label": tr("form.wi_fi_security"),
        onchange: (ev) => { c.security = ev.target.value; pw.hidden = c.security === "nopass"; } });
      for (const [v, name] of WIFI_SECURITY()) {
        const o = el("option", { value: v, text: name });
        if (v === c.security) o.selected = true;
        sec.appendChild(o);
      }
      const keeps = c.id && c.saved && c.saved !== "nopass";
      const pw = el("input", { type: "password", maxlength: "63", value: c.secret, autocomplete: "new-password",
        placeholder: keeps ? tr("form.saved_leave_empty_to_keep_it") : tr("form.password"), "aria-label": tr("form.wi_fi_password"),
        oninput: (ev) => { c.secret = ev.target.value; } });
      pw.hidden = c.security === "nopass";
      const rm = el("button", { class: "btn danger", text: tr("form.remove"), onclick: () => {
        f.creds.splice(i, 1); this._paintCreds(); this._moreSummary();
      } });
      return el("div", { class: "credrow" }, ssid, sec, pw, rm);
    });
    this._credList.replaceChildren(...rows);
    this._credAdd.hidden = f.creds.length >= MAX_CREDS;
  }

  /** The Wi-Fi networks to send, or a sentence saying what is wrong. A saved one without a new password keeps its own. */
  _formCreds() {
    const f = this._form;
    const out = [];
    for (const c of f.creds) {
      const ssid = c.ssid.trim();
      if (!ssid && !c.secret && !c.id) continue;       // an empty row left over
      if (!ssid || new TextEncoder().encode(ssid).length > 32) return { error: tr("form.a_wi_fi_name_is_1") };
      const keeps = c.id && c.saved && c.saved !== "nopass" && !c.secret;
      if (c.security === "WPA" && !keeps && (c.secret.length < 8 || c.secret.length > 63)) {
        return { error: tr("form.the_password_for_ssid_needs_8", { ssid }) };
      }
      if (c.security === "WEP" && !keeps && !c.secret) return { error: tr("form.type_the_password_for_ssid", { ssid }) };
      const o = { kind: "wifi", ssid, security: c.security };
      if (c.id) o.id = c.id;
      if (c.secret && c.security !== "nopass") o.secret = c.secret;
      if (c.label) o.label = c.label;
      out.push(o);
    }
    return { creds: out };
  }

  _renderExternalNote() {
    if (this._extNote) this._fillReachNote(this._extNote);
  }

  _durations() {
    const f = this._form;
    const list = [];
    if (f.editId) {
      const u = parseTime(f.orig.until);
      list.push(["keep", u ? tr("form.keep_current_end_when", { when: fmtWhen(u) }) : tr("form.keep_current_end_no_end"), undefined]);
    }
    list.push(
      ["3h", tr("form.n3_hours"), 3],
      ["tonight", tr("form.tonight_until_06_00"), hoursUntilMorning()],
      ["24h", tr("form.n24_hours"), 24],
      ["7d", tr("form.n7_days"), 168],
      ["forever", tr("form.no_end"), null]);
    return list;
  }

  _renderDurations() {
    const f = this._form;
    const list = this._durations();
    if (!list.some(([k]) => k === f.dur)) f.dur = f.editId ? "keep" : "tonight";
    const co = !!(f.co && f.co.trim());
    if (co) f.dur = "forever";
    this._durChips.replaceChildren(...list.map(([k, name]) => el("button", {
      class: "chip", text: name, "aria-pressed": String(f.dur === k), disabled: co && k !== "forever",
      onclick: () => { f.dur = k; this._renderDurations(); },
    })));
  }

  /* -------- public link and load */
  _setPublic(on) {
    const f = this._form;
    f.public = on;
    if (on) {
      // Fill in safe limits, keeping any the owner already chose.
      f.auth = false;
      if (!f.every) f.every = PUBLIC_LIMITS.every;
      if (!String(f.watchers).trim()) f.watchers = String(PUBLIC_LIMITS.watchers);
      if (!String(f.perMin).trim()) f.perMin = String(PUBLIC_LIMITS.per_minute);
      f.quiet = true;
      this._watchIn.value = f.watchers;
      this._perMinIn.value = f.perMin;
      this._quietCb.checked = true;
      this._syncAuth();
    }
    this._syncPublic();
  }

  _syncPublic() {
    const f = this._form;
    this._pubCb.checked = f.public;
    this._signinCard.hidden = f.public;
    this._pubNote.textContent = f.public
      ? tr("form.anyone_with_the_link_can_see")
      : tr("form.off_the_link_is_for_the");
    this._everyChips.replaceChildren(...EVERY_CHOICES().map(([v, name]) => el("button", {
      class: "chip", text: name, "aria-pressed": String((f.every || 0) === v),
      onclick: () => { f.every = v; this._syncPublic(); },
    })));
    this._syncAllRows();
    this._syncMore();
  }

  /** Repaint every device row (sign-in, public or the kind of share changed what they offer). */
  _syncAllRows() {
    for (const eid of (this._rows || new Map()).keys()) this._syncRow(eid);
  }

  _syncHistory() {
    const f = this._form;
    this._histChips.replaceChildren(...HISTORY_CHOICES().map(([v, name]) => el("button", {
      class: "chip", text: name, "aria-pressed": String(f.hist === v),
      onclick: () => { f.hist = v; this._syncHistory(); },
    })));
    this._hPeriod.hidden = f.hist !== "period";
    if (this._histCard) this._histCard.hidden = !!f.scope;   // presence / summaries show no history
  }

  /** The history setting the form asks for, or a sentence saying what is wrong. */
  _formHistory() {
    const f = this._form;
    if (f.hist === "none" || f.scope) return { hist: {} };
    if (f.hist !== "period") return { hist: { hours: f.hist } };
    const a = f.hFrom ? new Date(f.hFrom).getTime() / 1000 : NaN;
    const b = f.hTo ? new Date(f.hTo).getTime() / 1000 : NaN;
    if (!Number.isFinite(a)) return { error: tr("form.pick_when_the_history_period_starts"), focus: this._hFromIn };
    if (!Number.isFinite(b)) return { error: tr("form.pick_when_the_history_period_ends"), focus: this._hToIn };
    if (b <= a) return { error: tr("form.the_history_period_has_to_end"), focus: this._hToIn };
    return { hist: { from: a, to: b } };
  }

  /** The limits the form asks for, or a sentence saying what is wrong. */
  _formLimits() {
    const f = this._form;
    const lim = {};
    if (f.every) lim.every = f.every;
    for (const [key, val, min, what, inp] of [["watchers", f.watchers, 1, tr("form.people_watching_at_once"), this._watchIn],
      ["per_minute", f.perMin, 5, tr("form.requests_per_minute"), this._perMinIn]]) {
      if (!String(val).trim()) continue;
      const n = Number(val);
      if (!Number.isInteger(n) || n < min) return { error: tr("form.what_must_be_a_whole_number", { what, min }), focus: inp };
      lim[key] = n;
    }
    if (f.quiet) lim.quiet = true;
    // announce-seam: quiet hours for spoken messages, both times or none
    if (f.aqFrom || f.aqTo) {
      if (!f.aqFrom || !f.aqTo) return { error: tr("form.quiet_hours_need_a_start_and"), focus: f.aqFrom ? this._aqToIn : this._aqFromIn };
      if (f.aqFrom === f.aqTo) return { error: tr("form.quiet_hours_have_to_end_at"), focus: this._aqToIn };
      if ([...this._form.selected.values()].includes("announce")) lim.announce_quiet = `${f.aqFrom}-${f.aqTo}`;
    }
    return { lim };
  }

  /* -------- people in the form */
  _syncAuth() {
    const f = this._form;
    this._authCb.checked = f.auth;
    this._peopleWrap.hidden = !f.auth;
    this._renderFormPeople();
    this._syncAllRows();      // "ask for the code again" comes and goes with sign-in
  }

  _renderFormPeople() {
    const f = this._form;
    const items = [];
    for (const p of f.orig ? activePeople(f.orig) : []) {
      if (!f.winEdits.has(p.id)) f.winEdits.set(p.id, copyWins(p.windows));
      const li = el("li", null, el("div", { class: "who" }, el("b", { text: p.name }),
        el("span", { class: "muted small" }, tr("form.code"), el("span", { class: "code", text: p.code || "" }), tr("form.already_on_this_share"))));
      this._whenFor(li, `p:${p.id}`, p.name, f.winEdits.get(p.id));
      items.push(li);
    }
    f.people.forEach((p, i) => {
      if (!p.windows) p.windows = [];
      const li = el("li", null,
        el("div", { class: "who" }, el("b", { text: p.name }),
          p.code
            ? el("span", { class: "muted small" }, tr("form.code"), el("span", { class: "code", text: p.code }))
            : el("span", { class: "muted small", text: tr("form.a_code_is_made_for_them") })));
      const btn = this._whenFor(li, `n:${i}`, p.name, p.windows);
      btn.after(el("button", { class: "btn danger", text: tr("form.take_off"), onclick: () => {
        f.people.splice(i, 1);
        f.winOpen = new Set([...f.winOpen].filter((k) => !k.startsWith("n:")));
        this._renderFormPeople();
      } }));
      items.push(li);
    });
    if (!items.length) items.push(el("li", { class: "muted", text: tr("form.nobody_yet_add_each_person_who") }));
    if (f.orig) items.push(el("li", { class: "muted small", text: tr("form.remove_people_from_the_share_s") }));
    this._fPeopleList.replaceChildren(...items);
  }

  /** A person's "When" disclosure, added to their list item. Returns its button. */
  _whenFor(li, key, name, list) {
    const f = this._form;
    const open = f.winOpen.has(key);
    const btn = el("button", { class: "disc", "aria-expanded": String(open), title: tr("form.when_name_may_use_it", { name }),
      "data-when": key, text: tr("form.when_times", { times: winText(list) }) });
    const box = this._winEditor(list, () => { btn.textContent = tr("form.when_times", { times: winText(list) }); });
    box.hidden = !open;
    btn.addEventListener("click", () => {
      const now = box.hidden;
      box.hidden = !now;
      btn.setAttribute("aria-expanded", String(now));
      if (now) f.winOpen.add(key); else f.winOpen.delete(key);
    });
    li.append(btn, box);
    return btn;
  }

  /** Weekly time windows: days, from, to. Edits `list` in place. */
  _winEditor(list, onChange) {
    const box = el("div", { class: "wins" });
    const paint = () => {
      const kids = [];
      list.forEach((w, i) => {
        const over = el("span", { class: "muted small" });
        const sayOver = () => setText(over, w.from && w.to && w.to < w.from ? tr("form.runs_over_midnight") : "");
        const days = el("div", { class: "chips days", role: "group", "aria-label": tr("form.days") },
          ...DAY_KEYS.map((d) => el("button", {
            class: "chip day", text: DAY_SHORT()[d], "aria-pressed": String(w.days.includes(d)),
            onclick: (ev) => {
              const k = w.days.indexOf(d);
              if (k >= 0) w.days.splice(k, 1); else w.days.push(d);
              ev.currentTarget.setAttribute("aria-pressed", String(k < 0));
              onChange();
            },
          })));
        const from = el("input", { type: "time", value: w.from, "aria-label": tr("form.from"),
          oninput: (ev) => { w.from = ev.target.value; sayOver(); onChange(); } });
        const to = el("input", { type: "time", value: w.to, "aria-label": tr("form.to"),
          oninput: (ev) => { w.to = ev.target.value; sayOver(); onChange(); } });
        sayOver();
        kids.push(el("div", { class: "win" }, days,
          el("div", { class: "addrow" }, from, el("span", { class: "muted", text: tr("form.to_time") }), to, over,
            el("button", { class: "btn danger", text: tr("form.remove"), onclick: () => { list.splice(i, 1); paint(); onChange(); } }))));
      });
      if (!list.length) kids.push(el("p", { class: "muted small", text: tr("form.any_time_add_a_time_to") }));
      if (list.length < MAX_WINDOWS) {
        kids.push(el("button", { class: "btn", text: list.length ? tr("form.add_another_time") : tr("form.add_a_time"), onclick: () => {
          list.push({ days: ["mon", "tue", "wed", "thu", "fri"], from: "08:00", to: "18:00" });
          paint();
          onChange();
        } }));
      }
      box.replaceChildren(...kids);
    };
    paint();
    return box;
  }

  /** Add the typed person to the form. Returns false if it was not valid. */
  _addFormPerson() {
    const f = this._form;
    const name = f.pName.trim();
    const code = f.pCode.trim();
    const bad = (t, inp) => { this._pErr.textContent = t; this._pErr.hidden = false; inp.focus(); return false; };
    this._pErr.hidden = true;
    if (!name) return bad(tr("form.type_the_person_s_name_first"), this._pNameIn);
    if (code && (code.length < 6 || code.length > 32)) return bad(tr("form.a_code_needs_6_to_32"), this._pCodeIn);
    const taken = [...f.people, ...(f.orig ? activePeople(f.orig) : [])].map((p) => p.code).filter(Boolean);
    if (code && taken.includes(code)) return bad(tr("form.someone_on_this_share_already_has"), this._pCodeIn);
    f.people.push(code ? { name, code, windows: [] } : { name, windows: [] });
    f.pName = ""; f.pCode = "";
    this._pNameIn.value = ""; this._pCodeIn.value = "";
    this._renderFormPeople();
    this._pNameIn.focus();
    return true;
  }

  _setMode(m, initial) {
    const f = this._form;
    if (f.mode !== m) {
      f.mode = m;
      f.layoutTouched = true;
      if (!f.editId) f.selected = new Map();   // when editing, keep what is ticked
    }
    for (const b of this._modeSeg.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.mode === m));
    this._live.clear();
    this._rows = new Map();
    if (m === "dash") this._renderDashPicker(initial);
    else this._renderDevicePicker();
    this._updateCount();
  }

  /* -------- an entity row, shared by both pickers */
  _entityRow(eid) {
    const f = this._form;
    const st = this._hass.states[eid];
    const dom = domainOf(eid);
    const fits = this._allowed(eid);
    const row = el("div", { class: "erow" + (st && fits ? "" : " missing"),
      title: fits ? null : tr("form.does_not_fit_this_kind_of") });
    const cb = el("input", { type: "checkbox", checked: f.selected.has(eid), disabled: (!st || !fits) && !f.selected.has(eid),
      "aria-label": friendly(this._hass, eid),
      onchange: (ev) => {
        if (ev.target.checked) f.selected.set(eid, f.co.trim() ? "control" : (f.selected.get(eid) || "view"));
        else f.selected.delete(eid);
        this._syncRow(eid);
        this._updateCount();
      } });
    const stSpan = el("span", { class: "st", text: st ? stateText(st) : tr("form.not_found") });
    if (st) {
      if (!this._live.has(eid)) this._live.set(eid, []);
      this._live.get(eid).push(stSpan);
    }
    const txt = el("span", { class: "txt" },
      el("span", { class: "nm", text: friendly(this._hass, eid) }), el("span", { class: "id", text: eid }));
    row.appendChild(el("label", { class: "pick" }, cb, txt));
    row.appendChild(stSpan);
    const side = el("div", { class: "side" });
    if (NOTIFY_DOMAINS.has(dom)) {
      const w = el("span", { class: "wi", title: tr("form.you_will_be_notified_every_time") }, icon("warn"));
      side.appendChild(w);
    }
    let seg = null;
    const vo = el("span", { class: "viewonly", text: tr("form.see_only") });
    const limBtn = el("button", { class: "disc", "aria-expanded": "false", hidden: true,
      title: tr("form.limits_for_this_device"), onclick: () => this._toggleLim(eid) });
    side.appendChild(limBtn);
    if (SPEAKER_DOMAINS.has(dom)) {
      // announce-seam: a speaker can also take spoken messages ("Can announce"), apart from play/pause control.
      seg = el("div", { class: "seg", role: "group", "aria-label": tr("form.speaker") },
        el("button", { "data-a": "view", text: tr("form.see_only"), onclick: () => this._setAccess(eid, "view") }),
        dom === "media_player" ? el("button", { "data-a": "control", text: tr("form.can_control"), onclick: () => this._setAccess(eid, "control") }) : null,
        el("button", { "data-a": "announce", text: tr("form.can_announce"), onclick: () => this._setAccess(eid, "announce") }));
      side.appendChild(seg);
      vo.hidden = true;
    } else if (dom === "camera") {
      // intercom-seam: a camera is shared as a picture, live video, or live video with talking back.
      seg = el("div", { class: "seg", role: "group", "aria-label": tr("form.camera") },
        el("button", { "data-a": "view", text: tr("form.see_picture"), onclick: () => this._setAccess(eid, "view") }),
        el("button", { "data-a": "watch", text: tr("form.watch_live"), onclick: () => this._setAccess(eid, "watch") }),
        el("button", { "data-a": "talk", text: tr("form.watch_and_talk"), onclick: () => this._setAccess(eid, "talk") }));
      side.appendChild(seg);
      vo.hidden = true;
    } else if (CONTROL_DOMAINS.has(dom)) {
      seg = el("div", { class: "seg", role: "group", "aria-label": tr("form.access") },
        el("button", { "data-a": "view", text: tr("form.see_only"), onclick: () => this._setAccess(eid, "view") }),
        el("button", { "data-a": "control", text: tr("form.can_control"), onclick: () => this._setAccess(eid, "control") }));
      side.appendChild(seg);
      vo.hidden = true;
    }
    side.appendChild(vo);
    row.appendChild(side);
    const note = NOTIFY_DOMAINS.has(dom) ? el("div", { class: "notify", text: tr("form.you_will_be_notified_every_time") })
      : dom === "camera" || SPEAKER_DOMAINS.has(dom) ? el("div", { class: "notify", text: "" }) : null;   // intercom-seam: camera note; announce-seam: speaker note
    if (note) row.appendChild(note);
    const limBox = el("div", { class: "limbox", hidden: true });
    row.appendChild(limBox);
    const ctl = { row, cb, side, seg, vo, note, limBtn, limBox };
    if (!this._rows.has(eid)) this._rows.set(eid, []);
    this._rows.get(eid).push(ctl);
    this._paintRow(eid, ctl);
    return row;
  }

  _paintRow(eid, c) {
    const f = this._form;
    const on = f.selected.has(eid);
    c.cb.checked = on;
    c.side.hidden = !on;
    const acc = f.selected.get(eid) || "view";
    const co = !!f.co.trim();
    if (c.seg) {
      for (const b of c.seg.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.a === acc));
      c.seg.hidden = !!f.scope || co;    // presence / summaries are see only; a co-owner controls all
      c.vo.hidden = !(f.scope || co);
    }
    c.vo.textContent = co ? tr("form.full_control") : tr("form.see_only");
    if (c.note) c.note.hidden = !(on && acc === "control" && !f.scope && !f.public);
    if (c.note && domainOf(eid) === "camera") {   // intercom-seam: what live and talk need
      const live = on && (acc === "watch" || acc === "talk");
      c.note.textContent = !live ? "" : f.public || f.scope ? tr("form.this_kind_of_share_shows_a")
        : acc === "talk" && !f.auth ? tr("form.watch_and_talk_needs_sign_in")
        : acc === "talk" ? tr("form.they_can_watch_hear_and_talk")
        : tr("form.they_can_watch_live_video_and");
      c.note.hidden = !c.note.textContent;
    }
    if (c.note && SPEAKER_DOMAINS.has(domainOf(eid))) {   // announce-seam: what announcing needs
      const ann = on && acc === "announce";
      c.note.textContent = !ann ? "" : f.public || f.scope ? tr("form.this_kind_of_share_can_t")
        : !f.auth ? tr("form.announcing_needs_sign_in_with_codes")
        : domainOf(eid) === "media_player" ? tr("form.they_can_send_short_spoken_messages")
        : tr("form.they_can_send_short_spoken_messages_2");
      c.note.hidden = !c.note.textContent;
    }
    // Limits: only on something they can control, and only what the device can take.
    const specs = this._clampSpecs(eid);
    const show = on && acc === "control" && !f.public && !f.scope && !co && (specs.length > 0 || f.auth);
    const open = show && f.limOpen.has(eid);
    c.limBtn.hidden = !show;
    c.limBtn.setAttribute("aria-expanded", String(open));
    c.limBtn.textContent = this._limText(eid);
    if (open) c.limBox.replaceChildren(...this._limFields(eid, c, specs));
    else c.limBox.replaceChildren();
    c.limBox.hidden = !open;
  }

  _clampSpecs(eid) {
    const unit = this._hass.config && this._hass.config.unit_system && this._hass.config.unit_system.temperature;
    const specs = clampSpecs(eid, this._hass.states[eid], unit);
    // A limit saved before that the device no longer offers stays visible, so it can be cleared.
    for (const [k, r] of Object.entries(this._form.clamp.get(eid) || {})) {
      if (!specs.some((s) => s.key === k)) specs.push({ key: k, lo: Number(r[0]), hi: Number(r[1]), step: "any", label: CLAMP_LABELS()[k] || k });
    }
    return specs;
  }

  _limText(eid) {
    const f = this._form;
    const bits = Object.values(f.clamp.get(eid) || {}).map((r) => `${r[0]}–${r[1]}`);
    if (f.auth && f.confirm.has(eid)) bits.push(tr("form.code_again"));
    return bits.length ? tr("form.limits_join", { limits: bits.join(", ") }) : tr("form.limits");
  }

  _toggleLim(eid) {
    const f = this._form;
    if (f.limOpen.has(eid)) f.limOpen.delete(eid); else f.limOpen.add(eid);
    this._syncRow(eid);
  }

  /** The fields inside a device's Limits: ranges pre-filled with what the device can do, and the code again. */
  _limFields(eid, c, specs) {
    const f = this._form;
    const kids = [];
    let confirmEl = null;
    if (f.auth) {
      const cb = el("input", { type: "checkbox", checked: f.confirm.has(eid), onchange: (ev) => {
        if (ev.target.checked) f.confirm.add(eid); else f.confirm.delete(eid);
        for (const o of this._rows.get(eid) || []) if (o !== c) this._paintRow(eid, o); else o.limBtn.textContent = this._limText(eid);
      } });
      confirmEl = el("label", { class: "check" }, cb, el("span", { text: tr("form.ask_for_their_code_again_on") }));
    }
    const codeFirst = CODE_DOMAINS.has(domainOf(eid));
    if (confirmEl && codeFirst) kids.push(confirmEl);
    if (specs.length) {
      kids.push(el("p", { class: "muted small", text: tr("form.narrow_what_they_can_set_anything") }));
    }
    for (const sp of specs) {
      const cur = (f.clamp.get(eid) || {})[sp.key];
      const lo = el("input", { type: "number", step: String(sp.step), value: cur ? cur[0] : fmtNum(sp.lo),
        "aria-label": tr("form.label_lowest", { label: sp.label }), "data-clamp": `${sp.key}:lo` });
      const hi = el("input", { type: "number", step: String(sp.step), value: cur ? cur[1] : fmtNum(sp.hi),
        "aria-label": tr("form.label_highest", { label: sp.label }), "data-clamp": `${sp.key}:hi` });
      const upd = () => this._setClamp(eid, sp, lo.value, hi.value, c);
      lo.addEventListener("input", upd);
      hi.addEventListener("input", upd);
      kids.push(el("div", { class: "limrow" }, el("span", { class: "limlbl", text: sp.label }), lo,
        el("span", { class: "muted", text: tr("form.to_time") }), hi,
        el("span", { class: "muted small", text: tr("form.it_can_do_number_number2", { fmt_num: fmtNum(sp.lo), fmt_num2: fmtNum(sp.hi) }) })));
    }
    if (confirmEl && !codeFirst) kids.push(confirmEl);
    return kids;
  }

  _setClamp(eid, sp, a, b, c) {
    const f = this._form;
    const m = { ...(f.clamp.get(eid) || {}) };
    const lo = String(a).trim(), hi = String(b).trim();
    const full = (!lo && !hi) || (Number(lo) === Number(sp.lo) && Number(hi) === Number(sp.hi) && lo !== "" && hi !== "");
    if (full) delete m[sp.key]; else m[sp.key] = [lo, hi];
    if (Object.keys(m).length) f.clamp.set(eid, m); else f.clamp.delete(eid);
    // Do not rebuild the row being typed in; the same device shown twice gets the new values.
    for (const o of this._rows.get(eid) || []) if (o !== c) this._paintRow(eid, o); else o.limBtn.textContent = this._limText(eid);
  }

  /** What to share, with each device's limits, or a sentence saying what is wrong. */
  _formEntities() {
    const f = this._form;
    const ents = [];
    for (const [eid, access] of f.selected) {
      const co = !!f.co.trim();
      const e = { entity_id: eid, access: co ? "control" : (f.public || f.scope ? "view" : access) };
      if (e.access === "control" && !co) {
        const m = f.clamp.get(eid);
        if (m && Object.keys(m).length) {
          const specs = this._clampSpecs(eid);
          const out = {};
          for (const [k, [a, b]] of Object.entries(m)) {
            const what = ((specs.find((s) => s.key === k) || {}).label || k).toLowerCase();
            const lo = Number(a), hi = Number(b);
            if (String(a).trim() === "" || String(b).trim() === "" || !Number.isFinite(lo) || !Number.isFinite(hi)) {
              return { error: tr("form.name_give_the_what_limit_a", { name: friendly(this._hass, eid), what }), eid };
            }
            if (lo > hi) return { error: tr("form.name_the_lowest_what_is_above", { name: friendly(this._hass, eid), what }), eid };
            out[k] = [lo, hi];
          }
          e.clamp = out;
        }
        if (f.auth && f.confirm.has(eid)) e.confirm = true;
      }
      ents.push(e);
    }
    return { ents };
  }

  _syncRow(eid) {
    for (const c of this._rows.get(eid) || []) this._paintRow(eid, c);
  }

  _setAccess(eid, acc) {
    this._form.selected.set(eid, acc);
    this._syncRow(eid);
    this._updateCount();
  }

  _updateCount() {
    const sel = this._form.selected;
    const n = sel.size;
    const c = [...sel.values()].filter((a) => a === "control").length;
    const live = [...sel.values()].filter((a) => a === "watch" || a === "talk").length;   // intercom-seam
    const ann = [...sel.values()].filter((a) => a === "announce").length;   // announce-seam
    this._countEl.textContent = n ? tr("form.count_selected_c_live_ann", { n: tr("form.n_things", { n: n }), control: c ? tr("form.c_can_be_controlled", { n: c }) : live || ann ? "" : tr("form.all_see_only"), live: live ? tr("form.live_live", { live }) : "", announce: ann ? tr("form.ann_can_announce", { n: ann }) : "" }) : tr("form.nothing_selected_yet");
    if (this._aqWrap) this._aqWrap.hidden = !ann;   // announce-seam: quiet hours only matter with a speaker
  }

  /** The room (area) of an entity, or of its device; "" when none. */
  _roomOf(eid) {
    const h = this._hass;
    const ent = h.entities && h.entities[eid];
    if (!ent) return "";
    const dev = ent.device_id && h.devices ? h.devices[ent.device_id] : null;
    const areaId = ent.area_id || (dev && dev.area_id);
    const area = areaId && h.areas ? h.areas[areaId] : null;
    return (area && area.name) || "";
  }

  /* -------- pick devices */
  _renderDevicePicker() {
    const f = this._form;
    const search = el("input", { type: "search", placeholder: tr("form.search_by_name_room_or_entity"), value: f.search,
      "aria-label": tr("form.search_devices"), oninput: (ev) => { f.search = ev.target.value; this._filterPicker(); } });
    const list = el("div", { class: "picker" });
    const groups = new Map();
    const ids = new Set(Object.keys(this._hass.states));
    for (const eid of f.selected.keys()) ids.add(eid);   // shared things that are gone still show
    for (const eid of ids) {
      const d = domainOf(eid);
      if (HIDDEN_DOMAINS.has(d)) continue;
      if (PICKER_SKIP.has(d) && !f.selected.has(eid)) continue;
      if (f.scope && !SCOPE_DOMAINS[f.scope].has(d) && !f.selected.has(eid)) continue;   // presence / summaries only
      if (!groups.has(d)) groups.set(d, []);
      groups.get(d).push(eid);
    }
    const rank = (d) => { const i = DOMAIN_ORDER.indexOf(d); return i < 0 ? 100 : i; };
    const doms = [...groups.keys()].sort((a, b) => rank(a) - rank(b) || domainTitle(a).localeCompare(domainTitle(b)));
    this._pickGroups = [];
    for (const d of doms) {
      const ids = groups.get(d).sort((a, b) => friendly(this._hass, a).localeCompare(friendly(this._hass, b)));
      const head = el("div", { class: "group-h", text: domainTitle(d) });
      list.appendChild(head);
      const rows = [];
      for (const eid of ids) {
        const r = this._entityRow(eid);
        r.dataset.q = (friendly(this._hass, eid) + " " + eid + " " + domainTitle(d) + " " + this._roomOf(eid)).toLowerCase();
        rows.push(r);
        list.appendChild(r);
      }
      this._pickGroups.push({ head, rows });
    }
    if (!doms.length) list.appendChild(el("div", { class: "erow muted", text: tr("form.no_devices_found") }));
    this._noMatch = el("div", { class: "erow muted", text: tr("form.nothing_matches_that_search"), hidden: true });
    list.appendChild(this._noMatch);
    this._whatBody.replaceChildren(el("label", { class: "field", text: tr("form.tick_what_to_share") }), search, list);
    this._filterPicker();
  }

  _filterPicker() {
    const q = this._form.search.trim().toLowerCase().split(/\s+/).filter(Boolean);
    let any = false;
    for (const g of this._pickGroups || []) {
      let vis = 0;
      for (const r of g.rows) {
        const show = q.every((w) => r.dataset.q.includes(w));
        r.hidden = !show;
        if (show) vis++;
      }
      g.head.hidden = vis === 0;
      if (vis) any = true;
    }
    if (this._noMatch) this._noMatch.hidden = any || !(this._pickGroups || []).length;
  }

  /* -------- from a dashboard */
  async _loadDashboards() {
    this._dashErr = null;
    try {
      this._dash = await this._ws({ type: "xenia/dashboards" });
    } catch (e) {
      this._dashErr = errText(e);
    }
  }

  async _renderDashPicker() {
    const f = this._form;
    const body = this._whatBody;
    if (!this._dash && !this._dashErr) {
      body.replaceChildren(el("div", { class: "spin", text: tr("form.loading_your_dashboards") }));
      await this._loadDashboards();
      if (f !== this._form || f.mode !== "dash" || body !== this._whatBody) return;
    }
    if (this._dashErr) {
      body.replaceChildren(el("div", { class: "failure", text: tr("form.could_not_read_your_dashboards__dasherr", { error: this._dashErr }) }),
        el("div", { class: "actions" },
          el("button", { class: "btn", text: tr("form.try_again"), onclick: () => { this._dashErr = null; this._renderDashPicker(); } }),
          el("button", { class: "btn", text: tr("form.pick_devices_instead"), onclick: () => this._setMode("pick") })));
      return;
    }
    const dashes = (this._dash && this._dash.dashboards) || [];
    // When editing, find the view the share was made from.
    if (f.source) {
      const src = f.source;
      f.source = null;
      const norm = (v) => (v === undefined || v === null ? "" : String(v));
      const di = dashes.findIndex((d) => norm(d.url_path) === norm(src.dashboard));
      const vi = di >= 0 ? (dashes[di].views || []).findIndex((v) => norm(v.path) === norm(src.view)) : -1;
      if (vi >= 0) { f.dashIdx = di; f.viewIdx = vi; }
      else {
        f.mode = "pick";
        this._setMode("pick");
        this._whatBody.prepend(el("p", { class: "muted small", text: tr("form.the_dashboard_view_this_share_was") }));
        return;
      }
    }
    const usable = dashes.map((d, i) => [d, i]).filter(([d]) => d.views && d.views.length);
    if (!usable.length) {
      body.replaceChildren(el("p", { class: "muted", text: tr("form.no_dashboard_with_saved_views_was") }),
        el("button", { class: "btn", text: tr("form.pick_devices_instead"), onclick: () => this._setMode("pick") }));
      return;
    }
    if (f.dashIdx < 0 || !dashes[f.dashIdx] || !(dashes[f.dashIdx].views || []).length) { f.dashIdx = usable[0][1]; f.viewIdx = 0; }
    const dSel = el("select", { id: "dash", "aria-label": tr("form.dashboard"), onchange: (ev) => {
      f.dashIdx = Number(ev.target.value); f.viewIdx = 0; f.layoutTouched = true; this._pickView(true); this._fillViews(vSel);
    } });
    for (const [d, i] of dashes.map((d, i) => [d, i])) {
      const o = el("option", { value: String(i), text: d.title + (d.note === "auto" ? tr("form.automatic_nothing_to_copy") : (!(d.views || []).length ? " (empty)" : "")) });
      if (d.note === "auto" || !(d.views || []).length) o.disabled = true;
      if (i === f.dashIdx) o.selected = true;
      dSel.appendChild(o);
    }
    const vSel = el("select", { id: "view", "aria-label": tr("form.view"), onchange: (ev) => { f.viewIdx = Number(ev.target.value); f.layoutTouched = true; this._pickView(true); } });
    this._fillViews(vSel);
    this._viewBody = el("div");
    body.replaceChildren(
      el("div", { class: "row2" },
        el("div", null, el("label", { class: "field", for: "dash", text: tr("form.dashboard") }), dSel),
        el("div", null, el("label", { class: "field", for: "view", text: tr("form.view") }), vSel)),
      el("p", { class: "muted small", text: tr("form.the_share_keeps_this_view_s") }),
      this._viewBody);
    this._pickView(f.selected.size === 0);
  }

  _fillViews(vSel) {
    const f = this._form;
    const views = this._dash.dashboards[f.dashIdx].views;
    vSel.replaceChildren(...views.map((v, i) => {
      const o = el("option", { value: String(i), text: v.title || v.path });
      if (i === f.viewIdx) o.selected = true;
      return o;
    }));
  }

  _currentView() {
    const f = this._form;
    const d = this._dash && this._dash.dashboards[f.dashIdx];
    return d ? { dash: d, view: d.views[f.viewIdx] } : null;
  }

  _pickView(reset) {
    const f = this._form;
    const cur = this._currentView();
    this._live.clear();
    this._rows = new Map();
    if (!cur || !cur.view) { this._viewBody.replaceChildren(); return; }
    const cards = cur.view.cards || [];
    if (reset) {
      f.selected = new Map();
      for (const c of cards) for (const eid of c.entities || []) if (this._hass.states[eid] && this._allowed(eid)) f.selected.set(eid, f.co.trim() ? "control" : "view");
    }
    const kids = [];
    const inView = new Set();
    let count = 0;
    for (const c of cards) {
      if (c.type === "heading") { kids.push(el("div", { class: "vhead", text: c.title || "" })); continue; }
      const ents = c.entities || [];
      if (!ents.length) continue;
      count++;
      const box = el("div", { class: "vcard" });
      const title = c.title || (ents.length === 1 ? friendly(this._hass, ents[0]) : tr("form.card"));
      box.appendChild(el("div", { class: "vh", text: title }));
      for (const eid of ents) { inView.add(eid); box.appendChild(this._entityRow(eid)); }
      kids.push(box);
    }
    if (!count) kids.push(el("p", { class: "muted", text: tr("form.this_view_has_no_cards_with") }));
    // Ticked things that are not on this view (an edited share can have them): show so they can be unticked.
    const extra = [...f.selected.keys()].filter((eid) => !inView.has(eid));
    if (extra.length) {
      const box = el("div", { class: "vcard" }, el("div", { class: "vh", text: tr("form.also_shared_not_on_this_view") }));
      for (const eid of extra) box.appendChild(this._entityRow(eid));
      kids.push(box);
    }
    if (cur.view.skipped && cur.view.skipped.length) {
      const kinds = [...new Set(cur.view.skipped)].join(", ");
      kids.push(el("p", { class: "muted small", text: tr("form.not_included_count_without_devices_kinds", { n: tr("form.n_cards", { n: cur.view.skipped.length }), kinds }) }));
    }
    this._viewBody.replaceChildren(...kids);
    this._updateCount();
  }

  /* -------- create or save */
  async _save() {
    const f = this._form;
    if (f.busy) return;
    const err = (t, focus) => { this._formErr.textContent = t; this._formErr.hidden = false; if (focus) focus.focus(); };
    this._formErr.hidden = true;
    const label = f.label.trim();
    if (!label) return err(tr("form.give_the_share_a_name_first"), this._labelIn);
    if (!f.selected.size) return err(tr("form.tick_at_least_one_thing_to"));
    let maxN = null;
    if (String(f.maxUses).trim()) {
      maxN = Number(f.maxUses);
      if (!Number.isInteger(maxN) || maxN < 1) return err(tr("form.the_open_limit_must_be_a"), this._maxIn);
    }
    const fl = this._formLimits();
    if (fl.error) return err(fl.error, fl.focus);
    const fh = this._formHistory();
    if (fh.error) return err(fh.error, fh.focus);
    if (f.public) f.auth = false;
    if (f.auth && f.pName.trim() && !this._addFormPerson()) return;   // a typed name counts as added
    const people = f.auth ? f.people : [];
    if (f.auth && !people.length && !(f.orig && activePeople(f.orig).length)) {
      return err(tr("form.add_at_least_one_person_who"), this._pNameIn);
    }
    const fe = this._formEntities();
    if (fe.error) {
      f.limOpen.add(fe.eid);
      this._syncRow(fe.eid);
      const box = (this._rows.get(fe.eid) || [])[0];
      return err(fe.error, box ? box.limBox.querySelector("input[type=number]") : null);
    }
    const entities = fe.ents;
    // Times per person (only with sign-in).
    if (f.auth) {
      const all = [...f.people.map((p) => [p.name, p.windows || [], `n:${f.people.indexOf(p)}`]),
        ...(f.orig ? activePeople(f.orig).map((p) => [p.name, f.winEdits.get(p.id) || [], `p:${p.id}`]) : [])];
      for (const [nm, ws, key] of all) {
        const bad = winProblem(ws);
        if (bad) {
          f.winOpen.add(key);
          this._renderFormPeople();
          return err(`${nm}: ${bad}`, this._fPeopleList.querySelector(`[data-when="${CSS.escape(key)}"]`));
        }
      }
    }
    // Share level: opens on, presence / summaries, Wi-Fi.
    const opensOn = f.opensOn && !f.scope && !f.public ? { entity_id: f.opensOn.entity_id, state: f.opensOn.state.trim() } : null;
    if (opensOn) {
      if (!opensOn.state) { f.moreOpen = true; this._syncMore(); return err(tr("form.type_the_state_it_opens_on"), this._openState); }
      if (!entities.some((e) => e.access === "control")) {
        f.moreOpen = true; this._syncMore();
        return err(tr("form.opening_on_an_event_needs_something"), this._openCb);
      }
    }
    const fc = f.public ? { creds: [] } : this._formCreds();
    if (fc.error) { f.moreOpen = true; this._syncMore(); return err(fc.error); }
    // Co-owner home: named by its authority, the same check as the server's.
    let coNow = null;
    if (f.co.trim()) {
      coNow = cleanAuthority(f.co);
      f.moreOpen = true; this._syncMore();
      if (!coNow) return err(tr("form.name_the_other_home_by_its"), this._coIn);
      if (this._info && coNow === this._info.authority) return err(tr("form.that_is_this_home_paste_the"), this._coIn);
    }
    const coWas = f.origCo || null;
    const fa = this._formAddress();
    if (fa.error) { f.moreOpen = true; this._syncMore(); return err(fa.error, this._addrIn); }
    const presence = f.scope === "presence" ? "zone" : null;
    const stats = f.scope === "stats" ? { every: "hour", hours: f.statsHours } : null;
    const dur = this._durations().find(([k]) => k === f.dur);
    const cur = f.mode === "dash" ? this._currentView() : null;
    const busy = (on) => {
      f.busy = on;
      if (!this._createBtn) return;
      this._createBtn.disabled = on;
      this._createBtn.textContent = on ? (f.editId ? tr("form.saving") : tr("form.creating")) : (f.editId ? tr("form.save_changes") : tr("form.create_share"));
    };

    if (f.editId) {
      const o = f.orig;
      const msg = { type: "xenia/update", share_id: f.editId };
      if (label !== o.label) msg.label = label;
      const entsChanged = entSig(entities) !== entSig(o.entities || []);
      if (entsChanged) msg.entities = entities;
      if (cur && cur.view && (f.layoutTouched || entsChanged)) {
        msg.layout = cur.view.cards;
        msg.source = { dashboard: cur.dash.url_path, view: cur.view.path };
      } else if (f.mode === "pick" && f.layoutTouched && ((o.layout && o.layout.length) || o.source)) {
        msg.layout = null;     // back to a plain list
        msg.source = null;
      }
      if (dur && dur[0] === "forever") { if (o.until) msg.no_end = true; }
      else if (dur && typeof dur[2] === "number") msg.hours = dur[2];
      if (maxN !== (o.max_uses || null)) msg.max_uses = maxN;
      if (f.auth !== !!o.auth && !f.public) msg.auth = f.auth;
      if (f.public !== !!o.public) msg.public = f.public;
      if (limSig(fl.lim) !== limSig(o.limits || {})) msg.limits = fl.lim;
      if (histSig(fh.hist) !== histSig(o.history)) msg.history = fh.hist;
      const oa = o.address && o.address.mode && o.address.mode !== "auto" ? { mode: o.address.mode, ...(o.address.mode === "custom" ? { url: o.address.url } : {}) } : null;
      if (JSON.stringify(fa.address) !== JSON.stringify(oa)) msg.address = fa.address;
      const oOpen = o.opens_on && o.opens_on.entity_id ? { entity_id: o.opens_on.entity_id, state: String(o.opens_on.state) } : null;
      if (JSON.stringify(opensOn) !== JSON.stringify(oOpen)) msg.opens_on = opensOn;
      if (presence !== (o.presence || null)) msg.presence = presence;
      const oStats = o.stats_only && o.stats_only.every ? { every: "hour", hours: o.stats_only.hours } : null;
      if (JSON.stringify(stats) !== JSON.stringify(oStats)) msg.stats_only = stats;
      const credSig = (l) => JSON.stringify((l || []).map((c) => [c.id || "", c.ssid, c.security, c.label || ""]));
      const oCreds = (o.credentials || []).map((c) => ({ ...c, label: c.label || "" }));
      if (fc.creds.some((c) => c.secret) || credSig(fc.creds.map((c) => ({ ...c, label: c.label || "" }))) !== credSig(oCreds)) {
        msg.credentials = fc.creds;
      }
      // Times of people already on the share that changed.
      const pend = new Map();
      if (f.auth) {
        for (const p of activePeople(o)) {
          const ws = f.winEdits.get(p.id) || [];
          if (winSig(ws) !== winSig(p.windows)) pend.set(p.id, ws);
        }
      }
      const changed = Object.keys(msg).length > 2;
      const coChanged = coNow !== coWas;
      if (!changed && !people.length && !pend.size && !coChanged) return err(tr("form.nothing_has_changed_yet"));
      busy(true);
      let row = o, cutSay = "";
      try {
        // Withdraw co-ownership before narrowing the share (the server refuses the other order).
        if (coChanged && coWas && !coNow) {
          const r = await this._ws({ type: "xenia/co_owner", share_id: f.editId, home: null });
          this._setHome(f.editId, r.home);
          row.home = r.home || {};
          f.origCo = "";
        }
        // People first, so turning sign-in on never locks everyone out in between.
        // Their times go with them when sign-in is already on, else once it is.
        while (people.length) {
          const p = people[0];
          const before = new Set((row.people || []).map((x) => x.id));
          const add = { type: "xenia/person_add", share_id: f.editId, name: p.name };
          if (p.code) add.code = p.code;
          const ws = p.windows || [];
          if (ws.length && o.auth) add.windows = ws;
          row = await this._ws(add);
          people.shift();
          if (ws.length && !o.auth) {
            const np = (row.people || []).find((x) => !before.has(x.id) && !x.removed);
            if (np) { pend.set(np.id, ws); f.winEdits.set(np.id, ws); }
          }
        }
        if (changed) { row = await this._ws(msg); cutSay = row.cut_say || ""; }
        for (const [pid, ws] of pend) {
          row = await this._ws({ type: "xenia/person_windows", share_id: f.editId, person_id: pid, windows: ws });
        }
        // Name the co-owner once the share is full control with no end.
        if (coChanged && coNow) {
          const r = await this._ws({ type: "xenia/co_owner", share_id: f.editId, home: coNow });
          this._setHome(f.editId, r.home);
          row.home = r.home || {};
          f.origCo = coNow;
        }
      } catch (e) {
        busy(false);
        this._renderFormPeople();
        if (row !== o) { f.orig = row; this._putShare(row); this._renderFormPeople(); }
        return err(tr("form.could_not_save_error", { error: errText(e) }));
      }
      busy(false);
      this._showDone(cutSay ? { ...row, cut_say: cutSay } : row, true);
      return;
    }

    const msg = { type: "xenia/create", label, entities };
    if (cur && cur.view) {
      msg.layout = cur.view.cards;
      msg.source = { dashboard: cur.dash.url_path, view: cur.view.path };
    }
    if (dur && dur[0] === "forever") msg.no_end = true;
    else if (dur && typeof dur[2] === "number") msg.hours = dur[2];
    if (maxN) msg.max_uses = maxN;
    if (f.public) msg.public = true;
    if (Object.keys(fl.lim).length) msg.limits = fl.lim;
    if (Object.keys(fh.hist).length) msg.history = fh.hist;
    if (f.auth) {
      msg.auth = true;
      msg.people = people.map((p) => {
        const o = { name: p.name };
        if (p.code) o.code = p.code;
        if ((p.windows || []).length) o.windows = p.windows;
        return o;
      });
    }
    if (opensOn) msg.opens_on = opensOn;
    if (presence) msg.presence = presence;
    if (stats) msg.stats_only = stats;
    if (fc.creds.length) msg.credentials = fc.creds;
    if (fa.address) msg.address = fa.address;
    busy(true);
    let row;
    try {
      row = await this._ws(msg);
    } catch (e) {
      busy(false);
      err(tr("form.could_not_create_the_share_error", { error: errText(e) }));
      return;
    }
    let coErr = null;
    if (coNow) {
      try {
        const r = await this._ws({ type: "xenia/co_owner", share_id: row.id, home: coNow });
        row.home = r.home || {};
      } catch (e) {
        coErr = errText(e);
      }
    }
    busy(false);
    this._showDone(row, false);
    if (coErr) this._showError(tr("form.the_share_was_made_but_the", { error: coErr }));
  }

  _showDone(row, edited) {
    if (!edited) this._loadReach(false);
    const f = this._form;
    f.result = row;
    f.edited = edited;
    this._newBuilt = false;
    this._live.clear();
    this._syncNewTab();
    this._putShare(row);
    this._areas.new.replaceChildren(this._resultView(row, edited));
    this._areas.new.scrollIntoView({ block: "start" });
    this._refresh();
  }

  _resultView(s, edited) {
    const n = s.entities.length;
    const c = s.entities.filter((e) => e.access === "control").length;
    const things = tr("form.n_things", { n: n });
    const ctl = c ? (c === n ? tr("form.and_control_them") : tr("form.and_control_c_of_them", { n: c })) : "";
    const until = parseTime(s.until);
    const endAt = until ? fmtWhen(until) : "";
    const ends = until ? tr("form.it_ends_endat_endswith", { endAt, end_at: endAt.endsWith(".") ? "" : "." }) : tr("form.it_stays_on_until_you_turn");
    const people = activePeople(s);
    let say = tr("form.auth_can_see_things_ctl_on", { auth: s.auth ? tr("form.each_person_you_added_once_they") : tr("form.whoever_has_this_link"), things, control: ctl, ends });
    if (s.max_uses) say += tr("form.it_can_be_opened_count", { n: tr("form.n_times", { n: s.max_uses }) });
    const hm = s.home;
    if (hm && hm.co_owner) say = tr("form.only_the_co_owner_home_co_owner", { co_owner: hm.co_owner, things, co_owner_say: CO_SAY() });
    const box = el("div", { class: "card result" });
    box.appendChild(el("p", { class: "ok", text: edited ? tr("form.label_is_saved", { label: s.label }) : tr("form.label_is_ready", { label: s.label }) }));
    if (edited) box.appendChild(el("p", { class: "muted small", text: SAME_LINK() }));
    // More than a share holds: the server kept the first ones and says so.
    if (s.cut_say) box.appendChild(el("div", { class: "warnline", style: "color:var(--p-warn)" }, icon("warn"), el("span", { text: s.cut_say })));
    if (s.link) {
      if ((s.address || {}).mode !== "internal" && (s.address || {}).mode !== "custom") box.appendChild(this._reachNote());
      box.appendChild(el("p", { class: "muted small", text: `${LINK_SAY()} ${s.auth
        ? tr("form.each_person_also_needs_their_own")
        : tr("form.anyone_with_the_link_can_use")}` }));
      box.appendChild(el("div", { class: "link", text: s.link }));
      const acts = el("div", { class: "actions" },
        el("button", { class: "btn primary", text: tr("form.copy_link"), onclick: () => this._copy(s.link) }),
        el("button", { class: "btn", text: tr("form.show_qr"), onclick: () => this._showQr(s) }));
      if (navigator.share) acts.appendChild(el("button", { class: "btn", text: tr("form.share"), onclick: () => this._nativeShare(s) }));
      box.appendChild(acts);
    } else {
      box.appendChild(el("div", { class: "warnline" }, icon("warn"),
        el("span", { text: (s.address && s.address.say) || tr("form.home_assistant_has_no_address_to") })));
    }
    if (s.auth && people.length) {
      const ul = el("ul", { class: "plist" });
      for (const p of people) {
        ul.appendChild(el("li", null, el("div", { class: "who" }, el("b", { text: p.name }),
          el("span", { class: "muted small" }, tr("form.code"), el("span", { class: "code", text: p.code || "" })))));
      }
      box.append(el("label", { class: "field", text: tr("form.people_and_their_codes") }), ul,
        el("p", { class: "muted small", text: PEOPLE_SAY() }));
    }
    box.appendChild(el("p", { class: "say", text: say }));
    box.appendChild(el("div", { class: "actions" },
      edited ? null : el("button", { class: "btn", text: tr("form.make_another_share"), onclick: () => this._resetForm() }),
      el("button", { class: "btn", text: tr("form.see_all_shares"), onclick: () => this._resetForm("shared") })));
    return box;
  }

  /* ============================================================== Received */
  _buildReceived() {
    const area = this._areas.received;
    this._recvSpin = el("div", { class: "spin", text: tr("received.loading") });
    this._recvErrEl = el("div", { class: "failure", role: "alert", hidden: true });
    this._recvEmpty = el("div", { class: "card muted", hidden: true,
      text: tr("received.nothing_received_yet_when_someone_sends") });
    this._recvList = el("div");

    this._linkIn = el("input", { type: "url", id: "plink", placeholder: "https://…/scifx-share/…#k=…", autocomplete: "off", spellcheck: false });
    this._nameIn = el("input", { type: "text", id: "pname", maxlength: "80", placeholder: tr("received.mom_s_house") });
    this._codeIn = el("input", { type: "password", id: "pcode", maxlength: "32", autocomplete: "off", spellcheck: false, placeholder: tr("received.only_if_the_share_asks_for") });
    this._connectBtn = el("button", { class: "btn primary", text: tr("received.connect"), onclick: () => this._connect() });
    this._connectMsg = el("div", { role: "status" });
    const form = this._recvForm = el("div", { class: "card" },
      el("h2", { class: "sect", text: tr("received.connect_a_share") }),
      el("p", { class: "muted small", text: tr("received.someone_sent_you_a_xenia_link") }),
      el("label", { class: "field", for: "plink", text: tr("received.share_link") }), this._linkIn,
      el("label", { class: "field", for: "pname", text: tr("received.name_for_it_optional") }), this._nameIn,
      el("label", { class: "field", for: "pcode", text: tr("received.code_optional") }), this._codeIn,
      el("div", { class: "footer" }, this._connectBtn), this._connectMsg);
    for (const inp of [this._linkIn, this._nameIn, this._codeIn]) {
      inp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") this._connect(); });
    }
    this._dashBtn = el("button", { class: "btn", text: tr("received.add_a_dashboard_for_it"), onclick: () => this._addRecvDash() });
    this._dashMsg = el("div", { role: "status", class: "small" });
    const dash = this._recvDashCard = el("div", { class: "card", hidden: true },
      el("h2", { class: "sect", text: tr("received.a_dashboard_for_what_you_receive") }),
      el("p", { class: "muted small", text: tr("received.adds_shared_with_me_to_the") }),
      el("div", { class: "footer" }, this._dashBtn), this._dashMsg);
    area.replaceChildren(el("h2", { class: "sect", text: tr("received.shared_with_this_home") }),
      this._recvSpin, this._recvErrEl, this._recvEmpty, this._recvList, dash, form);
  }

  /** Uses Home Assistant's own dashboard commands, the same ones its settings page uses. */
  async _addRecvDash() {
    if (this._dashBusy) return;
    this._dashBusy = true;
    this._dashBtn.disabled = true;
    setText(this._dashMsg, "");
    const path = "xenia-received";
    try {
      const all = await this._ws({ type: "lovelace/dashboards/list" });
      if (!(all || []).some((d) => d.url_path === path)) {
        await this._ws({ type: "lovelace/dashboards/create", url_path: path, title: tr("received.shared_with_me"),
          icon: "mdi:home-group", show_in_sidebar: true, require_admin: false, mode: "storage" });
        await this._ws({ type: "lovelace/config/save", url_path: path,
          config: { strategy: { type: "custom:xenia-received" } } });
        setText(this._dashMsg, tr("received.added_it_is_in_the_sidebar"));
      } else {
        setText(this._dashMsg, tr("received.it_is_already_there_in_the"));
      }
    } catch (e) {
      setText(this._dashMsg, this._fail(tr("received.could_not_add_it"), e));
    } finally {
      this._dashBusy = false;
      this._dashBtn.disabled = false;
    }
  }

  _startRecvPoll() {
    this._loadReceived();
    if (this._recvTimer) return;
    this._recvTimer = setInterval(() => {
      if (this._tab === "received" && this.isConnected && document.visibilityState === "visible") this._loadReceived();
    }, 5000);
  }

  _stopRecvPoll() {
    clearInterval(this._recvTimer);
    this._recvTimer = null;
  }

  async _loadReceived() {
    if (!this._hass) return;
    if (this._recvLoading) return this._recvLoading;
    this._recvLoading = (async () => {
      try {
        const res = await this._ws({ type: "xenia/received" });
        this._recv = (res && res.links) || [];
        this._recvErr = null;
      } catch (e) {
        this._recvErr = this._fail(RECV_FAIL(), e);
      }
      this._renderReceived();
    })();
    try { await this._recvLoading; } finally { this._recvLoading = null; }
  }

  _renderReceived() {
    if (!this._recvList) return;
    this._recvSpin.hidden = this._recv !== null || !!this._recvErr;
    setText(this._recvErrEl, this._recvErr || "");
    this._recvErrEl.hidden = !this._recvErr;
    if (this._recv === null) return;
    const links = this._recv;
    this._recvEmpty.hidden = links.length > 0;
    // Nothing connected yet: the connect form comes first, and the dashboard is
    // offered once there is something to show on it.
    const empty = links.length === 0;
    this._recvDashCard.hidden = empty;
    const area = this._areas.received;
    if (empty && this._recvForm.nextSibling !== this._recvList) area.insertBefore(this._recvForm, this._recvList);
    if (!empty && area.lastChild !== this._recvForm) area.appendChild(this._recvForm);
    const seen = new Set();
    const order = [];
    for (const l of links) {
      const id = String(l.link_id);
      seen.add(id);
      let b = this._recvBlocks.get(id);
      if (!b) { b = this._recvBlock(id); this._recvBlocks.set(id, b); }
      this._paintRecv(b, l);
      order.push(b.root);
    }
    for (const [id, b] of this._recvBlocks) {
      if (!seen.has(id)) { b.root.remove(); this._recvBlocks.delete(id); }
    }
    const now = [...this._recvList.children];
    if (now.length !== order.length || now.some((c, i) => c !== order[i])) this._recvList.replaceChildren(...order);
  }

  _recvBlock(id) {
    const b = { id, link: null, pending: false, busy: false, sig: null, cardEls: [], spans: [] };
    b.title = el("b");
    b.sub = el("span", { class: "muted small" });
    b.pill = el("span", { class: "pill" });
    b.say = el("p", { class: "small" });
    b.signed = el("p", { class: "muted small" });
    b.cards = el("div", { class: "rcards" });
    b.disc = el("div", { class: "actions" });
    b.hist = el("div", { class: "rhist", hidden: true });
    b.histBtn = el("button", { class: "btn", text: tr("received.history"), "aria-expanded": "false", onclick: () => this._toggleHistory(b) });
    // Two owners: what both homes did with the device, read from the home that hosts it.
    b.coBox = el("div", { class: "ledger", hidden: true });
    b.coBtn = el("button", { class: "btn", text: tr("received.activity"), "aria-expanded": "false", onclick: () => this._toggleCoLedger(b) });
    b.root = el("div", { class: "card links", "data-link": id },
      el("div", { class: "lrow" }, el("div", { class: "txt" }, b.title, b.sub), b.pill),
      b.say, b.signed, b.cards, b.hist, b.coBox, el("div", { class: "actions" }, b.histBtn, b.coBtn), b.disc);
    this._paintDisc(b);
    return b;
  }

  _paintRecv(b, l) {
    b.link = l;
    if (b.disc && !b.pending && b.discStatus !== l.status) this._paintDisc(b);
    const title = l.title || l.label || l.home || tr("received.shared_home");
    setText(b.title, title);
    const sub = [];
    if (l.home && l.home !== title) sub.push(tr("received.from_home", { home: l.home }));
    if (l.label && l.label !== title) sub.push(`“${l.label}”`);
    const cards = l.view ? viewCards(l.view) : (l.cards || []);
    const ids = l.entity_ids || cardEntityIds(cards);
    sub.push(tr("received.n_shared_things", { n: ids.length }));
    setText(b.sub, sub.join(" · "));
    const [pt, pc] = RECV_STATUS()[l.status] || [l.status ? String(l.status).replace(/_/g, " ") : tr("received.not_connected"), "warn"];
    setText(b.pill, pt.charAt(0).toUpperCase() + pt.slice(1));
    const cls = "pill " + pc;
    if (b.pill.className !== cls) b.pill.className = cls;
    // Do not repeat the pill ("Connected" and "Connected.").
    const say = l.say && String(l.say).replace(/\.$/, "").toLowerCase() !== pt.toLowerCase() ? l.say : "";
    setText(b.say, say);
    b.say.hidden = !say;
    const signed = l.signed_in_as ? tr("received.signed_in_as_signed_in_as", { signed_in_as: l.signed_in_as }) : (l.auth ? tr("received.this_share_asks_for_a_code") : "");
    setText(b.signed, signed);
    b.signed.hidden = !signed;
    // A co-owned link reads the shared activity. Xenia versions whose received rows do
    // not say co_owner yet: offer it and let the other home answer.
    b.coBtn.hidden = l.co_owner === false || b.coNo === true;
    const sig = JSON.stringify([cards, ids]);
    if (sig !== b.sig) { b.sig = sig; this._buildRecvCards(b, cards, ids); }
  }

  async _toggleCoLedger(b) {
    const open = b.coBox.hidden;
    b.coBox.hidden = !open;
    b.coBtn.setAttribute("aria-expanded", String(open));
    b.coBtn.textContent = open ? tr("received.hide_activity") : tr("received.activity");
    if (!open) return;
    b.coBox.replaceChildren(el("div", { class: "spin", text: tr("received.asking_the_other_home") }));
    let res;
    try {
      res = await this._ws({ type: "xenia/co_ledger", link_id: b.link.link_id, limit: 50 });
    } catch (e) {
      const say = e && e.code === "co_owner_only"
        ? tr("received.activity_is_shared_with_a_co")
        : this._fail(tr("received.could_not_load_the_other_home"), e);
      b.coBox.replaceChildren(el("p", { class: "small muted", text: say }));
      if (e && e.code === "co_owner_only") b.coNo = true;
      return;
    }
    const rows = (res && res.rows) || [];
    const kids = [el("p", { class: "muted small", text: tr("received.both_homes_use_of_these_devices") })];
    if (!rows.length) kids.push(el("div", { class: "muted", text: tr("received.no_activity_yet") }));
    const ul = el("ul");
    for (const r of rows) {
      const [say, bad] = this._sayRow(r, null);
      const when = parseTime(r.at);
      ul.appendChild(el("li", { class: bad ? "bad" : "" }, say, el("span", { class: "t", text: when ? " · " + fmtWhen(when) : "" })));
    }
    if (rows.length) kids.push(ul);
    b.coBox.replaceChildren(...kids);
  }

  _cardHelpers() {
    if (!this._helpersP) {
      this._helpersP = typeof window.loadCardHelpers === "function"
        ? Promise.resolve().then(() => window.loadCardHelpers()).catch(() => null)
        : Promise.resolve(null);
    }
    return this._helpersP;
  }

  /** Make real Home Assistant cards for a received share; a plain list if that is not possible. */
  async _buildRecvCards(b, cards, ids) {
    const token = {};
    b.token = token;
    const helpers = await this._cardHelpers();
    if (b.token !== token) return;     // a newer config arrived meanwhile
    const kids = [];
    const cardEls = [];
    const spans = [];
    const listOf = (eids) => {
      const box = el("div", { class: "vcard" });
      for (const eid of eids) {
        const st = this._hass.states[eid];
        const span = el("span", { class: "st", text: st ? stateText(st) : tr("received.not_here_yet") });
        spans.push([eid, span]);
        box.appendChild(el("div", { class: "erow" },
          el("span", { class: "txt" }, el("span", { class: "nm", text: friendly(this._hass, eid) })), span));
      }
      return box;
    };
    if (helpers && typeof helpers.createCardElement === "function" && cards.length) {
      for (const cfg of cards) {
        let card = null;
        try {
          card = helpers.createCardElement(cfg);
          card.hass = this._hass;
        } catch (_e) {
          card = null;
        }
        const full = cfg && cfg.type === "heading";
        if (card) { cardEls.push(card); kids.push(el("div", { class: "rcard" + (full ? " full" : "") }, card)); }
        else {
          const eids = cardEntityIds([cfg]);
          if (eids.length) kids.push(el("div", { class: "rcard" }, listOf(eids)));
        }
      }
    } else if (ids.length) {
      kids.push(el("div", { class: "rcard full" }, listOf(ids)));
    }
    if (!kids.length) kids.push(el("p", { class: "muted small rcard full", text: tr("received.nothing_to_show_yet") }));
    b.cardEls = cardEls;
    b.spans = spans;
    b.cards.replaceChildren(...kids);
  }

  /** History of a received share: asked from the other home, inside the period they allow. */
  async _toggleHistory(b) {
    const open = b.hist.hidden;
    b.hist.hidden = !open;
    b.histBtn.setAttribute("aria-expanded", String(open));
    b.histBtn.textContent = open ? tr("received.hide_history") : tr("received.history");
    if (!open) return;
    b.hist.replaceChildren(el("div", { class: "spin", text: tr("received.asking_the_other_home") }));
    let res;
    try {
      res = await this._ws({ type: "xenia/history", link_id: b.link.link_id });
    } catch (e) {
      b.hist.replaceChildren(el("p", { class: "small", text: this._fail(tr("received.could_not_load_the_history"), e) }));
      return;
    }
    const when = (t) => new Date(t * 1000).toLocaleString(I18N.locale, { dateStyle: "medium", timeStyle: "short" });
    const kids = [el("p", { class: "muted small", text: tr("received.when_to_when2", { when: when(res.from), when2: when(res.to) }) +
      (res.cut ? tr("received.shortened_to_the_most_one_look") : ".") })];
    for (const ser of res.series || []) {
      const pts = (ser.points || []).filter((p) => p.t);
      const name = friendly(this._hass, ser.entity_id);
      const nums = pts.map((p) => Number(p.s)).filter((n) => Number.isFinite(n));
      const box = el("div", { class: "hrow" }, el("div", { class: "nm", text: name }));
      if (pts.length && nums.length === pts.length && nums.length > 1) {
        box.appendChild(spark(pts.map((p) => [p.t, Number(p.s)]), res.from, res.to));
        const lo = Math.min(...nums), hi = Math.max(...nums);
        box.appendChild(el("div", { class: "muted small", text: tr("received.low_lo_high_hi_now_nums", { lo, hi, now: nums[nums.length - 1] }) }));
      } else if (pts.length) {
        const list = el("ul", { class: "hlist" });
        for (const p of pts.slice(-12).reverse()) list.appendChild(el("li", { class: "small", text: `${when(p.t)}: ${String(p.s).replace(/_/g, " ")}` }));
        if (pts.length > 12) list.appendChild(el("li", { class: "muted small", text: tr("received.length_earlier_changes", { n: pts.length - 12 }) }));
        box.appendChild(list);
      } else {
        box.appendChild(el("div", { class: "muted small", text: tr("received.nothing_recorded_in_this_period") }));
      }
      kids.push(box);
    }
    b.hist.replaceChildren(...kids);
  }

  _paintDisc(b) {
    if (!b.pending) {
      const ended = b.link && ["revoked", "expired", "used_up", "invalid", "signed_out", "offline", "new_link"].includes(b.link.status);
      b.discStatus = b.link ? b.link.status : null;
      b.disc.replaceChildren(
        ended ? el("button", { class: "btn", text: tr("received.try_again"), title: tr("received.if_the_other_home_brought_the"),
          onclick: async (ev) => {
            ev.currentTarget.disabled = true;
            try { await this._ws({ type: "xenia/link_retry", link_id: b.link.link_id }); this._toast(tr("received.trying_again")); } catch (e) { this._showError(e, tr("received.could_not_try_again")); }
            setTimeout(() => this._loadReceived(), 3000);
          } }) : "",
        el("button", { class: "btn danger", text: tr("received.disconnect"),
          onclick: () => { b.pending = true; this._paintDisc(b); if (b.keep) b.keep.focus(); } }));
      b.keep = null;
      return;
    }
    const yes = el("button", { class: "btn danger solid", text: tr("received.disconnect"), onclick: () => this._disconnect(b, yes) });
    b.keep = el("button", { class: "btn", text: tr("received.keep"), onclick: () => { b.pending = false; this._paintDisc(b); } });
    b.disc.replaceChildren(el("div", { class: "confirm" },
      el("span", { class: "small", text: tr("received.disconnect_what_they_shared_and_its") }), b.keep, yes));
  }

  async _disconnect(b, yes) {
    if (b.busy) return;
    b.busy = true;
    yes.disabled = true;
    if (b.keep) b.keep.disabled = true;
    yes.textContent = tr("received.disconnecting");
    try {
      await this._ws({ type: "xenia/disconnect", link_id: b.link.link_id });
      this._toast(tr("received.disconnected"));
      this._recv = (this._recv || []).filter((l) => String(l.link_id) !== b.id);
      this._renderReceived();
    } catch (e) {
      b.pending = false;
      this._paintDisc(b);
      this._showError(e, tr("received.could_not_disconnect"));
    }
    b.busy = false;
    this._loadReceived();
  }

  async _connect() {
    if (this._connecting) return;
    const link = this._linkIn.value.trim();
    const name = this._nameIn.value.trim();
    const code = this._codeIn.value.trim();
    const show = (text, ok) => { this._connectMsg.className = ok ? "success" : "failure"; this._connectMsg.textContent = text; };
    if (!link) { show(tr("received.paste_the_link_first"), false); this._linkIn.focus(); return; }
    this._connecting = true;
    this._connectBtn.disabled = true;
    this._connectBtn.textContent = tr("received.connecting");
    this._connectMsg.textContent = "";
    try {
      const msg = { type: "xenia/connect", link };
      if (name) msg.name = name;
      if (code) msg.code = code;
      const res = await this._ws(msg);
      show(tr("received.connected_res_it_shows_up_above", { title: res && res.title ? tr("received.to_title", { title: res.title }) : "" }), true);
      this._linkIn.value = "";
      this._nameIn.value = "";
      this._codeIn.value = "";
      if (this._tab !== "received") this._setTab("received");
      await this._loadReceived();
      const b = res && res.link_id !== undefined ? this._recvBlocks.get(String(res.link_id)) : null;
      if (b) b.root.scrollIntoView({ block: "start", behavior: "smooth" });
    } catch (e) {
      const c = e && e.code;
      if (c === "need_code") {
        show(NEED_CODE(), false);
        this._codeIn.focus();
      } else if (c === "bad_code") {
        show(errText(e), false);
        this._codeIn.focus();
        this._codeIn.select();
      } else {
        show(e && typeof e.code === "string" ? errText(e) : this._fail(tr("received.could_not_connect"), e), false);
      }
    } finally {
      this._connecting = false;
      this._connectBtn.disabled = false;
      this._connectBtn.textContent = tr("received.connect");
    }
  }
}

if (typeof customElements !== "undefined" && !customElements.get("xenia-panel")) {
  customElements.define("xenia-panel", XeniaPanel);
}
