/* Xenia share page. Plain ES2020, no build step, no frameworks.
 *
 * Every piece of server text reaches the screen through textContent or
 * createElement, never innerHTML. The secret is read from the #k= fragment and
 * only ever sent as the X-Scifx-Key header to this same origin. The fragment is
 * left in the address on purpose: "Add to Home Screen" saves the address, and on
 * iPhone a home-screen app does not share storage with Safari, so the address
 * is the only thing that can carry the share. Browsers never send a fragment to
 * any server. It is also kept in localStorage on this device as a fallback. */
'use strict';

(() => {
  const tr = window.XeniaI18n.t;   // the words, in the reader's language (i18n.js)
  const SENSITIVE = new Set(['lock', 'cover', 'alarm_control_panel', 'valve']);
  const SWITCHY = new Set(['light', 'switch', 'input_boolean', 'fan', 'siren', 'media_player']);
  const NS = 'http://www.w3.org/2000/svg';

  const app = document.getElementById('app');
  const toastEl = document.getElementById('toast');
  const netEl = document.getElementById('net');

  const S = {
    id: null, key: null, info: null,
    hello: null,          // last /hello reply (label, home, auth, ...)
    session: null,        // X-Scifx-Session value when signed in
    who: null,            // signed-in name
    refreshing: false,
    ents: new Map(),      // entity_id -> latest entity
    views: new Map(),     // entity_id -> [view]
    stopped: false,       // true once a final screen is shown
    viewOnlyHinted: false,
    pill: null,
  };

  // ------------------------------------------------------------------ DOM
  function h(tag, props, ...kids) {
    const n = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v == null || v === false) continue;
        if (k === 'class') n.className = v;
        else if (k === 'text') n.textContent = v;
        else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
        else n.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (const c of kids.flat()) {
      if (c == null || c === false) continue;
      n.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return n;
  }

  let uidN = 0;
  const uid = () => 'p' + (++uidN);

  // ---------------------------------------------------------------- icons
  const C = (x, y, r) => `M${x - r} ${y}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0`;
  const R = (x, y, w, hh, r) =>
    `M${x + r} ${y}h${w - 2 * r}a${r} ${r} 0 0 1 ${r} ${r}v${hh - 2 * r}a${r} ${r} 0 0 1 -${r} ${r}` +
    `h-${w - 2 * r}a${r} ${r} 0 0 1 -${r} -${r}v-${hh - 2 * r}a${r} ${r} 0 0 1 ${r} -${r}z`;

  const ICONS = {
    bulb: ['M9 18h6', 'M10 21h4', 'M12 3a6 6 0 0 0-3.5 10.9c.6.5.9 1.2.9 2.1h5.2c0-.9.3-1.6.9-2.1A6 6 0 0 0 12 3z'],
    lock: [R(4, 11, 16, 10, 2), 'M8 11V7a4 4 0 0 1 8 0v4', 'M12 15v2'],
    lockOpen: [R(4, 11, 16, 10, 2), 'M8 11V7a4 4 0 0 1 7.7-1.5', 'M12 15v2'],
    door: ['M3 21h18', 'M6 21V4.5A1.5 1.5 0 0 1 7.5 3h9A1.5 1.5 0 0 1 18 4.5V21', 'M14.5 12h.01'],
    doorOpen: ['M3 21h18', 'M6 21V3h12v18', 'M6 3l7 3v15', 'M10.5 12h.01'],
    window: [R(4, 3, 16, 18, 1.5), 'M12 3v18', 'M4 12h16'],
    thermo: ['M14 14.8V5a2 2 0 0 0-4 0v9.8a4 4 0 1 0 4 0z', 'M12 10v6'],
    droplet: ['M12 3.5s6 6.4 6 10.8a6 6 0 0 1-12 0C6 9.9 12 3.5 12 3.5z'],
    motion: [C(12, 12, 2), 'M7.8 7.8a6 6 0 0 0 0 8.4', 'M16.2 7.8a6 6 0 0 1 0 8.4',
      'M4.9 4.9a10 10 0 0 0 0 14.2', 'M19.1 4.9a10 10 0 0 1 0 14.2'],
    plug: ['M9 3v5', 'M15 3v5', 'M6 8h12v3a6 6 0 0 1-12 0V8z', 'M12 17v4'],
    blinds: ['M3 4h18', 'M5 4v12h14V4', 'M5 8h14', 'M5 12h14', 'M12 16v3'],
    fan: [C(12, 12, 1.6), 'M12 10.4C11 6 12 3 14.5 3S18 6 13.4 11', 'M13.6 12c4.4-1 7.4 0 7.4 2.5S18 18 13 13.4',
      'M12 13.6c1 4.4 0 7.4-2.5 7.4S6 18 10.6 13', 'M10.4 12C6 13 3 12 3 9.5S6 6 11 10.6'],
    sparkle: ['M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z',
      'M18.5 15.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z'],
    dot: [C(12, 12, 8), C(12, 12, 2.5)],
    power: ['M12 3v8', 'M6.3 6.8a8 8 0 1 0 11.4 0'],
    bell: ['M6 16v-5a6 6 0 0 1 12 0v5l1.5 2h-15z', 'M10 20.5a2 2 0 0 0 4 0'],
    shield: ['M12 3l7.5 3v5.5c0 4.6-3.2 8.3-7.5 9.5-4.3-1.2-7.5-4.9-7.5-9.5V6z'],
    play: ['M8 5.5v13l10-6.5z'],
    press: [C(12, 12, 8), C(12, 12, 3.5)],
    garage: ['M3 21V9l9-6 9 6v12', 'M7 21v-9h10v9', 'M7 15h10', 'M7 18h10'],
    bolt: ['M13 2.5L5 13.5h6l-1 8 8-11h-6z'],
    battery: [R(3, 7, 16, 10, 2), 'M21 11v2', 'M6 10v4', 'M9 10v4'],
    sun: [C(12, 12, 4), 'M12 2v2', 'M12 20v2', 'M4.9 4.9l1.4 1.4', 'M17.7 17.7l1.4 1.4', 'M2 12h2', 'M20 12h2',
      'M4.9 19.1l1.4-1.4', 'M17.7 6.3l1.4-1.4'],
    sliders: ['M4 7h10', 'M18 7h2', 'M4 17h4', 'M12 17h8', C(16, 7, 2), C(10, 17, 2)],
    list: ['M9 6h11', 'M9 12h11', 'M9 18h11', 'M4.5 6h.01', 'M4.5 12h.01', 'M4.5 18h.01'],
    tv: [R(3, 5, 18, 12, 2), 'M8 21h8', 'M12 17v4'],
    person: [C(12, 8, 4), 'M4.5 21a7.5 7.5 0 0 1 15 0'],
    home: ['M3.5 11L12 4l8.5 7', 'M6 9.5V20h12V9.5', 'M10 20v-5h4v5'],
    valve: ['M4 9v6', 'M20 9v6', 'M4 12h16', 'M12 12V6', 'M8.5 6h7'],
    gauge: ['M4.6 17a8 8 0 1 1 14.8 0', 'M12 13l3.5-4'],
    minus: ['M6 12h12'],
    plus: ['M12 6v12', 'M6 12h12'],
    check: ['M5 12.5l4.5 4.5L19 7.5'],
    clock: [C(12, 12, 8.5), 'M12 7.5V12l3 2'],
    eye: ['M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z', C(12, 12, 2.8)],
    link: ['M10 14a4.5 4.5 0 0 0 6.4 0l3-3a4.5 4.5 0 0 0-6.4-6.4l-1 1',
      'M14 10a4.5 4.5 0 0 0-6.4 0l-3 3a4.5 4.5 0 0 0 6.4 6.4l1-1'],
    moon: ['M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z'],
    wifiOff: ['M2 8.8a15 15 0 0 1 4.2-2.6', 'M10.7 5.1A15 15 0 0 1 22 8.8', 'M5 12.6a10 10 0 0 1 5.2-2.5',
      'M16.5 11a10 10 0 0 1 2.5 1.6', 'M8.5 16.4a5 5 0 0 1 7 0', 'M12 20h.01', 'M3 3l18 18'],
    alert: ['M12 3.5L2.5 20h19z', 'M12 10v4.5', 'M12 17.5h.01'],
    stop: [R(7, 7, 10, 10, 1.5)],
    up: ['M12 19V5', 'M6 11l6-6 6 6'],
    down: ['M12 5v14', 'M6 13l6 6 6-6'],
    prev: ['M6 6v12', 'M18 6l-9 6 9 6z'],
    next: ['M18 6v12', 'M6 6l9 6-9 6z'],
    pause: ['M9 5.5v13', 'M15 5.5v13'],
  };

  function icon(name) {
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.setAttribute('class', 'i');
    for (const d of ICONS[name] || ICONS.dot) {
      const p = document.createElementNS(NS, 'path');
      p.setAttribute('d', d);
      svg.append(p);
    }
    return svg;
  }

  function iconFor(e) {
    const d = e.domain, dc = (e.attributes || {}).device_class, s = e.state;
    switch (d) {
      case 'light': return 'bulb';
      case 'switch': return dc === 'switch' ? 'power' : 'plug';
      case 'input_boolean': return 'power';
      case 'fan': return 'fan';
      case 'siren': return 'bell';
      case 'lock': return s === 'locked' || s === 'locking' ? 'lock' : 'lockOpen';
      case 'cover':
        if (dc === 'garage') return 'garage';
        if (dc === 'door' || dc === 'gate') return s === 'closed' ? 'door' : 'doorOpen';
        if (dc === 'window') return 'window';
        return 'blinds';
      case 'valve': return 'valve';
      case 'binary_sensor':
        if (dc === 'garage_door') return 'garage';
        if (dc === 'door' || dc === 'opening') return s === 'on' ? 'doorOpen' : 'door';
        if (dc === 'window') return 'window';
        if (dc === 'motion' || dc === 'occupancy' || dc === 'presence') return 'motion';
        if (dc === 'moisture') return 'droplet';
        if (['smoke', 'gas', 'carbon_monoxide', 'co', 'safety', 'problem', 'tamper'].includes(dc)) return 'shield';
        if (dc === 'battery' || dc === 'battery_charging') return 'battery';
        if (dc === 'power' || dc === 'plug') return 'plug';
        if (dc === 'lock') return s === 'on' ? 'lockOpen' : 'lock';
        if (dc === 'light') return 'bulb';
        if (dc === 'heat' || dc === 'cold') return 'thermo';
        return 'dot';
      case 'sensor':
        if (dc === 'temperature') return 'thermo';
        if (dc === 'humidity' || dc === 'moisture' || dc === 'precipitation') return 'droplet';
        if (['power', 'energy', 'current', 'voltage', 'apparent_power'].includes(dc)) return 'bolt';
        if (dc === 'battery') return 'battery';
        if (dc === 'illuminance') return 'sun';
        if (dc === 'timestamp' || dc === 'duration') return 'clock';
        return 'gauge';
      case 'climate': case 'water_heater': return 'thermo';
      case 'scene': return 'sparkle';
      case 'script': return 'play';
      case 'button': case 'input_button': return 'press';
      case 'number': case 'input_number': return 'sliders';
      case 'select': case 'input_select': return 'list';
      case 'media_player': return 'tv';
      case 'person': case 'device_tracker': return s === 'home' ? 'home' : 'person';
      case 'alarm_control_panel': return 'shield';
      case 'event': return dc === 'doorbell' ? 'bell' : 'press';
      case 'weather': case 'sun': return 'sun';
      default: return 'dot';
    }
  }

  // --------------------------------------------------------- human words
  const cap = (s) => {
    const t = String(s).replace(/_/g, ' ');
    return t.charAt(0).toUpperCase() + t.slice(1);
  };
  const onOff = (s) => (s === 'on' ? tr("page.on") : s === 'off' ? tr("page.off") : cap(s));

  function fmtNum(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return null;
    return n.toLocaleString(undefined, { maximumFractionDigits: Math.abs(n) < 10 ? 2 : 1 });
  }
  function withUnit(v, unit) {
    const n = fmtNum(v);
    if (n == null) return cap(v);
    if (!unit) return n;
    return unit === '%' ? n + '%' : n + ' ' + unit;
  }

  const HVAC = { off: tr("page.off"), heat: tr("page.heat"), cool: tr("page.cool"), heat_cool: tr("page.heat_cool"), auto: tr("page.auto"), dry: tr("page.dry"), fan_only: tr("page.fan") };
  const HVAC_ACTION = { heating: tr("page.heating"), cooling: tr("page.cooling"), idle: tr("page.idle"), off: tr("page.off"), drying: tr("page.drying"), fan: tr("page.fan"), preheating: tr("page.warming_up") };
  const ALARM = {
    disarmed: tr("page.disarmed"), armed_home: tr("page.armed_home"), armed_away: tr("page.armed_away"), armed_night: tr("page.armed_night"),
    armed_vacation: tr("page.armed_vacation"), armed_custom_bypass: tr("page.armed"), triggered: tr("page.alarm"), arming: tr("page.arming"),
    pending: tr("page.pending"), disarming: tr("page.disarming"),
  };

  function binaryWord(dc, on) {
    if (['door', 'window', 'opening', 'garage_door'].includes(dc)) return on ? tr("page.open") : tr("page.closed");
    if (['motion', 'occupancy', 'presence'].includes(dc)) return on ? tr("page.detected") : tr("page.clear");
    if (dc === 'moisture') return on ? tr("page.wet") : tr("page.dry");
    if (['smoke', 'gas', 'co', 'carbon_monoxide', 'safety'].includes(dc)) return on ? tr("page.alarm_2") : tr("page.clear");
    if (dc === 'lock') return on ? tr("page.unlocked") : tr("page.locked");
    if (dc === 'battery') return on ? tr("page.low") : tr("page.normal");
    if (dc === 'problem') return on ? tr("page.problem") : 'OK';
    if (dc === 'connectivity') return on ? tr("page.connected") : tr("page.disconnected");
    return on ? tr("page.on") : tr("page.off");
  }

  // An event (a doorbell press): its state is when it last happened.
  function eventText(s, a) {
    const t = Date.parse(s);
    if (Number.isNaN(t)) return tr("page.not_yet");
    const d = new Date(t);
    const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const today = d.toDateString() === new Date().toDateString();
    const when = today ? time : `${d.toLocaleDateString([], { day: 'numeric', month: 'short' })}, ${time}`;
    const verb = a.device_class === 'doorbell' ? tr("page.rang") : a.device_class === 'button' ? tr("page.pressed") : tr("page.last");
    return tr("page.verb_today_when", { verb, today: today ? 'at ' : '', when });
  }

  function humanState(e) {
    const s = e.state, a = e.attributes || {};
    if (s === 'unavailable') return tr("page.unavailable");
    if (e.domain === 'event') return eventText(s, a);
    if (s === 'unknown') return tr("page.unknown");
    switch (e.domain) {
      case 'light':
        if (s === 'on' && a.brightness != null) return tr("page.on_max", { max: Math.max(1, Math.round(a.brightness / 2.55)) });
        return onOff(s);
      case 'fan':
        if (s === 'on' && a.percentage != null) return tr("page.on_round", { percent: Math.round(a.percentage) });
        return onOff(s);
      case 'switch': case 'input_boolean': case 'siren': case 'automation': return onOff(s);
      case 'lock':
        return ({ locked: tr("page.locked"), unlocked: tr("page.unlocked"), locking: tr("page.locking"), unlocking: tr("page.unlocking"),
          jammed: tr("page.jammed"), open: tr("page.open"), opening: tr("page.opening") })[s] || cap(s);
      case 'cover': case 'valve': {
        const w = ({ open: tr("page.open"), closed: tr("page.closed"), opening: tr("page.opening"), closing: tr("page.closing") })[s] || cap(s);
        const p = a.current_position;
        return s === 'open' && p != null && p > 0 && p < 100 ? tr("page.open_p", { percent: p }) : w;
      }
      case 'binary_sensor':
        if (s !== 'on' && s !== 'off') return cap(s);
        return binaryWord(a.device_class, s === 'on');
      case 'sensor':
        if (a.device_class === 'timestamp') {
          const t = Date.parse(s);
          return Number.isNaN(t) ? cap(s) : new Date(t).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' });
        }
        return withUnit(s, a.unit_of_measurement);
      case 'number': case 'input_number': return withUnit(s, a.unit_of_measurement);
      case 'climate': {
        const mode = a.hvac_action && a.hvac_action !== 'idle' ? HVAC_ACTION[a.hvac_action] || cap(a.hvac_action)
          : HVAC[s] || cap(s);
        const cur = fmtNum(a.current_temperature);
        return cur != null ? `${cur}° · ${mode}` : mode;
      }
      case 'water_heater': return cap(s);
      case 'person': case 'device_tracker':
        return s === 'home' ? tr("page.home") : s === 'not_home' ? tr("page.away") : cap(s);
      case 'scene': return tr("page.scene");
      case 'script': return s === 'on' ? tr("page.running") : tr("page.ready");
      case 'button': case 'input_button': return tr("page.button");
      case 'media_player': {
        const w = ({ playing: tr("page.playing"), paused: tr("page.paused"), idle: tr("page.idle"), off: tr("page.off"), on: tr("page.on"),
          standby: tr("page.standby"), buffering: tr("page.buffering") })[s] || cap(s);
        return a.media_title && (s === 'playing' || s === 'paused') ? `${w} · ${a.media_title}` : w;
      }
      case 'alarm_control_panel': return ALARM[s] || cap(s);
      default: return withUnit(s, a.unit_of_measurement);
    }
  }

  function tone(e) {
    const s = e.state, a = e.attributes || {}, dc = a.device_class;
    if (s === 'unavailable' || s === 'unknown') return 'na';
    switch (e.domain) {
      case 'light': case 'switch': case 'input_boolean': case 'fan': case 'siren':
        return s === 'on' ? 'on' : 'off';
      case 'lock':
        return s === 'locked' ? 'secure' : s === 'jammed' ? 'alert' : 'attn';
      case 'cover':
        if (s === 'closed') return 'off';
        return dc === 'garage' || dc === 'door' || dc === 'gate' ? 'attn' : 'on';
      case 'valve': return s === 'closed' ? 'off' : 'on';
      case 'binary_sensor':
        if (s !== 'on') return 'off';
        if (['door', 'window', 'opening', 'garage_door', 'lock'].includes(dc)) return 'attn';
        if (['smoke', 'gas', 'co', 'carbon_monoxide', 'moisture', 'safety', 'problem'].includes(dc)) return 'alert';
        return 'on';
      case 'climate':
        if (a.hvac_action === 'heating' || a.hvac_action === 'preheating') return 'heat';
        if (a.hvac_action === 'cooling') return 'cool';
        return s === 'off' ? 'off' : 'calm';
      case 'media_player': return s === 'playing' ? 'on' : 'off';
      case 'alarm_control_panel':
        return s === 'triggered' ? 'alert' : s === 'disarmed' ? 'attn' : 'secure';
      case 'person': case 'device_tracker': return s === 'home' ? 'on' : 'off';
      case 'script': return s === 'on' ? 'on' : 'off';
      default: return 'off';
    }
  }

  function agoText(iso) {
    const t = Date.parse(iso || '');
    if (Number.isNaN(t)) return '';
    const sec = (Date.now() - t) / 1000;
    if (sec < 45) return tr("page.updated_just_now");
    const m = Math.round(sec / 60);
    if (m < 60) return tr("page.updated_m_min_ago", { m: m });
    const hr = Math.floor(m / 60);
    if (hr < 24) return tr("page.updated_hr_h_ago", { h: hr });
    const days = Math.floor(hr / 24);
    if (days === 1) return tr("page.updated_yesterday");
    if (days < 7) return tr("page.updated_days_days_ago", { days });
    return tr("page.updated_date", { date: new Date(t).toLocaleDateString([], { day: 'numeric', month: 'short' }) });
  }

  function untilText(iso) {
    if (!iso) return { text: tr("page.no_end_date"), soon: false };
    const end = new Date(iso);
    if (Number.isNaN(end.getTime())) return { text: tr("page.no_end_date"), soon: false };
    const now = new Date();
    const ms = end - now;
    if (ms <= 0) return { text: tr("page.ended"), soon: true };
    const time = end.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const dayDiff = Math.round((new Date(end).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 864e5);
    let text;
    if (dayDiff === 0) text = tr("page.until_time", { time });
    else if (dayDiff === 1) text = tr("page.until_tomorrow_time", { time });
    else if (dayDiff < 7) text = tr("page.until_tolocaledatestring_time", { end: end.toLocaleDateString([], { weekday: 'long' }), time });
    else text = tr("page.until_tolocaledatestring_time_2", { end: end.toLocaleDateString([], { day: 'numeric', month: 'short' }), time });
    const mins = Math.ceil(ms / 60000);
    if (mins <= 60) text += tr("page.mins_min_left", { mins });
    return { text, soon: mins <= 15, ended: false, ms };
  }

  const isOn = (e) => (e.domain === 'media_player'
    ? !['off', 'standby', 'unavailable', 'unknown'].includes(e.state)
    : e.state === 'on');
  const nameOf = (v, e) => v.nameOverride || (e.attributes || {}).friendly_name || e.entity_id;

  // -------------------------------------------------------------- secret
  function readCreds() {
    const m = location.pathname.match(/\/scifx-share\/([^/]+)\/?$/);
    let id = null;
    if (m) { try { id = decodeURIComponent(m[1]); } catch { id = null; } }
    let key = null;
    const hm = location.hash.match(/[#&]k=([^&]+)/);
    if (hm) { try { key = decodeURIComponent(hm[1]); } catch { key = hm[1]; } }
    if (id) {
      const slot = 'xenia:' + id;
      try {
        if (key) localStorage.setItem(slot, key);
        else key = localStorage.getItem(slot);
      } catch { /* storage blocked: the link in the address still works */ }
      // A home-screen icon saved from a bare address gets the secret back.
      if (key && !hm) history.replaceState(null, '', location.pathname + '#k=' + encodeURIComponent(key));
    }
    return { id, key };
  }

  // Shares that count opens hand out a pass at the counted open; the rest of
  // the visit sends it. Kept for this tab only, like the "opened" mark.
  function readPass() {
    try { return sessionStorage.getItem('xenia:' + S.id + ':pass') || null; } catch { return null; }
  }
  function savePass(v) {
    try { if (v) sessionStorage.setItem('xenia:' + S.id + ':pass', v); else sessionStorage.removeItem('xenia:' + S.id + ':pass'); } catch { /* ignore */ }
  }

  function forgetKey() {
    forgetSession();
    try { localStorage.removeItem('xenia:' + S.id); sessionStorage.removeItem('xenia:' + S.id + ':opened'); } catch { /* ignore */ }
  }

  // Sign-in session for shares that ask for a code. Kept next to the secret,
  // per share id, so a home-screen icon stays signed in.
  function readSession() {
    try { return localStorage.getItem('xenia:' + S.id + ':session') || null; } catch { return null; }
  }
  function saveSession(v) {
    S.session = v || null;
    try { if (v) localStorage.setItem('xenia:' + S.id + ':session', v); } catch { /* ignore */ }
  }
  function forgetSession() {
    S.session = null;
    S.who = null;
    try { localStorage.removeItem('xenia:' + S.id + ':session'); } catch { /* ignore */ }
  }

  // ----------------------------------------------------------------- API
  function apiUrl(path) { return '/api/scifx-share/' + encodeURIComponent(S.id) + path; }

  function apiInit(method, body, signal) {
    const init = { method, cache: 'no-store', referrerPolicy: 'no-referrer', signal,
      headers: { 'X-Scifx-Key': S.key, Accept: method === 'GET' && !body ? 'application/json, text/event-stream' : 'application/json' } };
    if (S.session) init.headers['X-Scifx-Session'] = S.session;
    const pass = readPass();
    if (pass) init.headers['X-Scifx-Pass'] = pass;
    if (body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    return init;
  }

  async function api(path, method = 'GET', body) {
    let res;
    try { res = await fetch(apiUrl(path), apiInit(method, body)); } catch { return { net: true, status: 0, body: {} }; }
    let data = null;
    try { data = await res.json(); } catch { /* not JSON */ }
    return { net: false, status: res.status, body: data && typeof data === 'object' ? data : {} };
  }

  // Map a refusal to its screen. Returns true when a final screen was shown.
  function refusalScreen(status, body, inStream) {
    const say = typeof body.say === 'string' ? body.say : '';
    if (body.code === 'slow_down' || body.code === 'full') {
      // Busy, not refused: a live page keeps what it shows and reconnects later;
      // a page still loading waits a minute and tries again by itself.
      if (inStream) return false;
      showScreen('busy', say, retryLoad);
      clearTimeout(S.busyTimer);
      S.busyTimer = setTimeout(retryLoad, 60000);
      return true;
    }
    if (status === 401 || body.code === 'sign_in' || body.code === 'signed_out') {
      forgetSession(); showSignIn(say); return true;
    }
    if (status === 404) { forgetKey(); showScreen('invalid', say); return true; }
    // push-seam: opens used up end new opens only; this phone may still come back from a notification.
    if (status === 410) { if (body.code !== 'used_up') forgetKey(); showScreen('ended', say); return true; }
    if (status === 429) { showScreen('too_many', say); return true; }
    if (status === 403) { showScreen('closed', say); return true; }
    return false;
  }

  // -------------------------------------------------------------- screens
  const SCREENS = {
    incomplete: ['link', tr("page.this_link_is_incomplete"), tr("page.open_the_full_link_you_were")],
    invalid: ['link', tr("page.this_link_is_not_valid"), tr("page.check_that_you_opened_the_whole")],
    ended: ['moon', tr("page.this_share_has_ended"), tr("page.thank_you_you_can_close_this")],
    too_many: ['clock', tr("page.too_many_attempts"), tr("page.wait_a_few_minutes_and_try")],
    closed: ['lock', tr("page.not_available_right_now"), tr("page.ask_the_person_who_sent_the")],
    busy: ['clock', tr("page.busy_right_now"), tr("page.many_people_are_looking_this_page")],
    offline: ['wifiOff', tr("page.you_are_offline"), tr("page.check_your_connection_this_page_will")],
    error: ['alert', tr("page.something_went_wrong"), tr("page.the_home_did_not_answer_try")],
  };

  function showScreen(kind, say, retry) {
    stopStream();
    if (kind !== 'offline' && kind !== 'error' && kind !== 'busy') S.stopped = true;
    const [ic, title, fallback] = SCREENS[kind];
    // The server's sentence is shown as is, unless it only repeats the title.
    const text = say && say.replace(/\.$/, '') !== title ? say : fallback;
    const kids = [
      h('div', { class: `screen-ico tone-${kind}` }, icon(ic)),
      h('h1', { class: 'screen-title', text: title }),
      h('p', { class: 'screen-text', text }),
    ];
    if (retry) kids.push(h('button', { type: 'button', class: 'btn primary', onclick: retry, text: tr("page.try_again") }));
    app.replaceChildren(h('section', { class: 'screen' }, kids));
    app.removeAttribute('aria-busy');
    document.title = S.info && S.info.label ? S.info.label : 'Xenia';
    netEl.hidden = true;
    const b = app.querySelector('h1');
    if (b) { b.setAttribute('tabindex', '-1'); b.focus({ preventScroll: true }); }
  }

  // -------------------------------------------------------------- sign in
  function showSignIn(say) {
    stopStream();
    S.stopped = true; // no reconnects or ticks until signed in again
    const info = S.hello || S.info || {};
    const id = uid(), errId = uid();
    const input = h('input', { id, class: 'code-in', type: 'text', name: 'code', autocomplete: 'one-time-code',
      autocapitalize: 'none', autocorrect: 'off', spellcheck: 'false', enterkeyhint: 'go', maxlength: '64',
      'aria-describedby': errId });
    const err = h('p', { id: errId, class: 'signin-err', role: 'alert' });
    const btn = h('button', { type: 'submit', class: 'btn primary signin-btn', text: tr("page.sign_in") });
    const form = h('form', { class: 'signin-form', novalidate: true },
      h('label', { class: 'code-label', for: id, text: tr("page.your_code") }), input, err, btn);
    let busy = false;
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (busy) return;
      const code = input.value.trim();
      if (!code) { err.textContent = tr("page.type_the_code_you_were_given"); input.focus(); return; }
      busy = true;
      err.textContent = '';
      btn.classList.add('busy');
      btn.setAttribute('aria-disabled', 'true');
      const r = await api('/signin', 'POST', { code });
      busy = false;
      btn.classList.remove('busy');
      btn.removeAttribute('aria-disabled');
      if (r.net) { err.textContent = tr("page.no_connection_check_your_internet_and"); return; }
      if (r.status === 200 && r.body.ok && typeof r.body.session === 'string' && r.body.session) {
        saveSession(r.body.session);
        S.who = typeof r.body.name === 'string' && r.body.name ? r.body.name : null;
        showLoading();
        loadState();
        return;
      }
      const s = typeof r.body.say === 'string' ? r.body.say : '';
      if (r.status === 403 || r.status === 429 || r.body.code === 'bad_code') {
        err.textContent = s || (r.status === 429 ? tr("page.too_many_tries_wait_a_few") : tr("page.that_code_is_not_right"));
        input.select();
        return;
      }
      if (r.status === 404 || r.status === 410) { refusalScreen(r.status, r.body); return; }
      err.textContent = s || tr("page.that_did_not_work_try_again");
    });
    app.replaceChildren(h('section', { class: 'screen signin' },
      h('div', { class: 'screen-ico tone-signin' }, icon('person')),
      h('h1', { class: 'screen-title', text: info.label || tr("page.shared_with_you") }),
      h('p', { class: 'signin-from', text: tr("page.from_home", { home: info.home || tr("page.home_fallback") }) }),
      h('p', { class: 'screen-text', text: say || tr("page.sign_in_with_the_code_you") }),
      form));
    app.removeAttribute('aria-busy');
    document.title = info.label || 'Xenia';
    netEl.hidden = true;
    input.focus({ preventScroll: true });
  }

  async function signOut(btn) {
    if (btn.getAttribute('aria-disabled') === 'true') return;
    btn.setAttribute('aria-disabled', 'true');
    const r = await api('/signout', 'POST', {});
    btn.removeAttribute('aria-disabled');
    if (r.net) { toast(tr("page.no_connection_check_your_internet_and")); return; }
    // Whatever the server said, this phone is no longer signed in.
    forgetSession();
    showSignIn(tr("page.you_are_signed_out"));
  }

  // --------------------------------------------------------------- toast
  let toastTimer = 0;
  function toast(msg, ms) {
    toastEl.textContent = msg;
    toastEl.hidden = false;
    requestAnimationFrame(() => toastEl.classList.add('show'));
    clearTimeout(toastTimer);
    toastTimer = setTimeout(toastOff, ms || 4500);
  }
  function toastOff() {
    clearTimeout(toastTimer);
    toastEl.classList.remove('show');
    setTimeout(() => { if (!toastEl.classList.contains('show')) toastEl.hidden = true; }, 300);
  }

  // ------------------------------------------------------------- confirm
  const dlg = document.getElementById('confirm');
  function confirmAsk(question, verb) {
    return new Promise((resolve) => {
      const q = document.getElementById('confirm-q');
      const note = document.getElementById('confirm-note');
      const yes = document.getElementById('confirm-yes');
      const no = document.getElementById('confirm-no');
      q.textContent = question;
      note.textContent = tr("page.this_moves_something_in_the_real");
      yes.textContent = verb;
      const back = document.activeElement;
      let settled = false;
      const done = (r) => {
        if (settled) return;
        settled = true;
        yes.removeEventListener('click', onYes);
        no.removeEventListener('click', onNo);
        dlg.removeEventListener('cancel', onNo);
        dlg.removeEventListener('click', onBackdrop);
        if (dlg.open) dlg.close();
        if (back && back.focus) back.focus({ preventScroll: true });
        resolve(r);
      };
      const onYes = () => done(true);
      const onNo = (ev) => { if (ev && ev.type === 'cancel') ev.preventDefault(); done(false); };
      const onBackdrop = (ev) => { if (ev.target === dlg) done(false); };
      yes.addEventListener('click', onYes);
      no.addEventListener('click', onNo);
      dlg.addEventListener('cancel', onNo);
      dlg.addEventListener('click', onBackdrop);
      if (typeof dlg.showModal === 'function') {
        dlg.showModal();
        no.focus();
      } else {
        resolve(window.confirm(question)); // very old browsers only
      }
    });
  }

  // -------------------------------------------------------------- actions
  const VERB = { lock: tr("page.lock"), unlock: tr("page.unlock"), open: tr("page.open"), close: tr("page.close"), stop: tr("page.stop") };

  async function act(eid, action, data, confirm) {
    const body = { entity_id: eid, action, data: data || {} };
    if (confirm) body.confirm = confirm;
    const r = await api('/act', 'POST', body);
    if (r.net) { toast(tr("page.no_connection_check_your_internet_and")); return false; }
    if (r.status === 200 && r.body.ok && r.body.entity) { applyEntity(r.body.entity, true); return true; }
    // This device asks for the person's code on every use.
    if (r.status === 403 && r.body.code === 'confirm' && !confirm) {
      const code = await askCode();
      return code ? act(eid, action, data, code) : false;
    }
    const say = typeof r.body.say === 'string' && r.body.say ? r.body.say : tr("page.that_did_not_work_try_again_2");
    if (r.status === 410 || r.status === 401 || (r.status === 404 && ['unknown', 'bad_secret'].includes(r.body.code))) {
      refusalScreen(r.status, r.body);
      return false;
    }
    toast(say);
    return false;
  }

  // Home Assistant accepting a command is not the device doing it: a cloud lock can say yes
  // and stay locked. After a lock, cover, valve or alarm action the page says it was sent and
  // waits for the device's own state, which arrives on the page's usual updates.
  const WAIT_MS = 30000;
  const waiting = new Map(); // entity_id -> { want, says, timer }
  function expectedStates(domain, action) {
    if (domain === 'lock') {
      return ({ unlock: ['unlocked', 'unlocking', 'open', 'opening'], open: ['open', 'opening', 'unlocked', 'unlocking'],
        lock: ['locked', 'locking'] })[action] || null;
    }
    if (domain === 'cover' || domain === 'valve') {
      return ({ open: ['open', 'opening'], close: ['closed', 'closing'] })[action] || null;
    }
    if (domain === 'alarm_control_panel') {
      if (action === 'disarm') return ['disarmed'];
      if (action === 'trigger') return ['triggered'];
      if (action.startsWith('arm_')) return [`armed_${action.slice(4)}`, 'arming'];
    }
    return null;
  }
  function waitForDevice(e, action, name) {
    const was = waiting.get(e.entity_id);
    if (was) { clearTimeout(was.timer); waiting.delete(e.entity_id); }
    const want = expectedStates(e.domain, action);
    if (!want || want.includes(e.state)) return;
    const w = { want, says: tr("page.sent_waiting_for_name", { name }), timer: 0 };
    w.timer = setTimeout(() => {
      if (waiting.get(e.entity_id) !== w) return;
      waiting.delete(e.entity_id);
      toast(tr("page.name_hasn_t_reported_back_yet", { name }), 8000);
    }, WAIT_MS);
    waiting.set(e.entity_id, w);
    toast(w.says, WAIT_MS);
  }
  function deviceReported(e) {
    const w = waiting.get(e.entity_id);
    if (!w || !w.want.includes(e.state)) return;
    clearTimeout(w.timer);
    waiting.delete(e.entity_id);
    if (toastEl.textContent === w.says) toastOff();
  }

  // The code asked again, in the page's own dialog style.
  function needsDeviceCode(e, action) {
    const a = e.attributes || {};
    if (!a.code_format) return false;
    if (e.domain === 'lock') return true;
    return e.domain === 'alarm_control_panel' && (action === 'disarm' || a.code_arm_required !== false);
  }

  function askCode(question) {
    return new Promise((resolve) => {
      const inp = h('input', { type: 'password', inputmode: 'numeric', autocomplete: 'one-time-code', class: 'code-in', 'aria-label': tr("page.your_code") });
      const ok = h('button', { type: 'submit', class: 'btn primary', text: tr("page.go") });
      const no = h('button', { type: 'button', class: 'btn', text: tr("page.cancel") });
      const form = h('form', { method: 'dialog', class: 'ask' },
        h('p', { class: 'ask-q', text: question || tr("page.type_your_code_to_do_that") }), inp, h('div', { class: 'ask-btns' }, no, ok));
      const dlg = h('dialog', { class: 'sheet' }, form);
      document.body.append(dlg);
      const done = (v) => { if (dlg.open) dlg.close(); dlg.remove(); resolve(v); };
      form.addEventListener('submit', (ev) => { ev.preventDefault(); done(inp.value.trim() || null); });
      no.addEventListener('click', () => done(null));
      dlg.addEventListener('cancel', (ev) => { ev.preventDefault(); done(null); });
      dlg.showModal();
      inp.focus();
    });
  }

  // A camera picture, fetched with the share's headers (an <img src> can't send them).
  async function loadSnapshot(eid, img, note) {
    note.textContent = tr("page.loading_picture");
    let res;
    try { res = await fetch(apiUrl('/snapshot?entity=' + encodeURIComponent(eid)), apiInit('GET')); } catch { note.textContent = tr("page.no_connection"); return; }
    if (!res.ok) {
      let say = tr("page.the_camera_did_not_answer");
      try { const b = await res.json(); if (b && typeof b.say === 'string' && b.say) say = b.say; } catch { /* not JSON */ }
      note.textContent = say;
      return;
    }
    const url = URL.createObjectURL(await res.blob());
    if (img.dataset.url) URL.revokeObjectURL(img.dataset.url);
    img.dataset.url = url;
    img.src = url;
    img.hidden = false;
    note.textContent = tr("page.taken") + new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }

  function cameraBox(eid) {
    const img = h('img', { class: 'snap', alt: tr("page.camera_picture"), hidden: true });
    const note = h('span', { class: 'snap-note' });
    const again = h('button', { type: 'button', class: 'btn', text: tr("page.new_picture") });
    again.addEventListener('click', () => loadSnapshot(eid, img, note));
    setTimeout(() => loadSnapshot(eid, img, note), 0);
    const box = h('div', { class: 'snapbox' }, img, h('div', { class: 'snap-row' }, note, again));
    // intercom-seam: live video and talk (intercom.js) add themselves to a camera the share lets them watch.
    if (window.XeniaIntercom) window.XeniaIntercom.camera(eid, box, { img, note, snap: () => loadSnapshot(eid, img, note), ent: () => S.ents.get(eid), url: apiUrl, init: apiInit });
    return box;
  }

  // The Wi-Fi the owner shared. The password is fetched only when asked for.
  function wifiCard(c) {
    const out = h('div', { class: 'wifi-out' });
    const show = h('button', { type: 'button', class: 'btn primary', text: tr("page.show_password_and_qr") });
    show.addEventListener('click', async () => {
      const r = await api('/credential?id=' + encodeURIComponent(c.id));
      if (r.status !== 200 || !r.body.ok) { toast(typeof r.body.say === 'string' && r.body.say ? r.body.say : tr("page.that_did_not_work_try_again_2")); return; }
      const qr = h('div', { class: 'wifi-qr' });
      // As a picture, never as markup: an SVG in an <img> cannot run anything.
      if (r.body.qr_svg) qr.append(h('img', { src: 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(r.body.qr_svg), alt: tr("page.join_code") }));
      out.replaceChildren(
        r.body.qr_svg ? qr : h('span'),
        h('p', { class: 'wifi-line' }, h('span', { class: 'k', text: tr("page.network") }), h('b', { text: r.body.ssid })),
        h('p', { class: 'wifi-line' }, h('span', { class: 'k', text: tr("page.password") }), h('b', { class: 'pw', text: r.body.secret || '(none)' })),
        h('p', { class: 'wifi-hint', text: tr("page.point_your_phone_camera_at_the") }));
      show.remove();
    });
    return h('article', { class: 'tile wifi' },
      h('div', { class: 'top' }, h('span', { class: 'ico wifi-ico', 'aria-hidden': 'true', text: '📶' }),
        h('div', { class: 'txt' }, h('span', { class: 'name', text: c.label || tr("page.wi_fi") }),
          h('span', { class: 'state', text: c.ssid }))),
      out, show);
  }

  function setBusy(v, el, on) {
    v.busy = on;
    v.root.classList.toggle('is-busy', on);
    if (el) el.classList.toggle('busy', on);
    for (const c of v.controls) {
      for (const i of c.inputs) {
        // aria-disabled keeps keyboard focus where it was; clicks are ignored while busy.
        if (on) i.setAttribute('aria-disabled', 'true');
        else i.removeAttribute('aria-disabled');
        if (i.tagName === 'SELECT') i.disabled = on;
      }
    }
  }

  async function run(v, action, data, busyEl) {
    if (v.busy) return false;
    const e = S.ents.get(v.eid);
    if (!e) return false;
    if (SENSITIVE.has(e.domain) && action !== 'stop') {
      const verb = VERB[action] || cap(action);
      const ok = await confirmAsk(tr("page.verb_the_nameof", { verb, name: nameOf(v, e) }), verb);
      if (!ok) { syncControls(v); return false; }
    }
    // A lock or an alarm that asks for its own code: asked here, sent with this one request, kept nowhere.
    if (needsDeviceCode(e, action)) {
      const code = await askCode(tr("page.type_the_code_for_the_nameof", { name: nameOf(v, e) }));
      if (!code) { syncControls(v); return false; }
      data = { ...(data || {}), code };
    }
    setBusy(v, busyEl, true);
    const ok = await act(e.entity_id, action, data);
    setBusy(v, busyEl, false);
    if (ok) { const now = S.ents.get(v.eid) || e; waitForDevice(now, action, nameOf(v, now)); }
    // Success: show what the server returned. Failure: put the control back.
    syncControls(v);
    return ok;
  }

  function primaryAction(e) {
    const A = new Set(e.actions || []);
    if (!A.size) return null;
    const d = e.domain;
    if (SWITCHY.has(d)) {
      const on = isOn(e);
      let a = on ? 'turn_off' : 'turn_on';
      if (!A.has(a)) a = A.has('toggle') ? 'toggle' : null;
      return a && { action: a, label: on ? tr("page.turn_off") : tr("page.turn_on") };
    }
    if (d === 'lock') return e.state === 'locked' ? A.has('unlock') && { action: 'unlock', label: tr("page.unlock") }
      : A.has('lock') && { action: 'lock', label: tr("page.lock") };
    if (d === 'cover' || d === 'valve') return e.state === 'closed' ? A.has('open') && { action: 'open', label: tr("page.open") }
      : A.has('close') && { action: 'close', label: tr("page.close") };
    if (d === 'scene' && A.has('activate')) return { action: 'activate', label: tr("page.run") };
    if (d === 'script' && A.has('run')) return { action: 'run', label: tr("page.run") };
    if ((d === 'button' || d === 'input_button') && A.has('press')) return { action: 'press', label: tr("page.press") };
    return null;
  }

  // ------------------------------------------------------------- controls
  function switchCtl(v) {
    const b = h('button', { type: 'button', class: 'switch', role: 'switch' },
      h('span', { class: 'track', 'aria-hidden': 'true' }, h('span', { class: 'knob' })));
    b.addEventListener('click', () => {
      if (v.busy) return;
      const e = S.ents.get(v.eid);
      const pa = e && primaryAction(e);
      if (!pa) return;
      b.setAttribute('aria-checked', String(!isOn(e)));
      run(v, pa.action, {}, b);
    });
    return { el: b, inputs: [b], sync(e) {
      b.setAttribute('aria-checked', String(isOn(e)));
      b.setAttribute('aria-label', nameOf(v, e));
    } };
  }

  function pressCtl(v, action, label) {
    const txt = h('span', { text: label });
    const b = h('button', { type: 'button', class: 'btn run' }, icon(v.ent.domain === 'scene' ? 'sparkle' : 'play'), txt);
    let doneTimer = 0;
    b.addEventListener('click', async () => {
      if (v.busy) return;
      const ok = await run(v, action, {}, b);
      if (ok) {
        b.classList.add('done');
        txt.textContent = tr("page.done");
        clearTimeout(doneTimer);
        doneTimer = setTimeout(() => { b.classList.remove('done'); txt.textContent = label; }, 1800);
      }
    });
    return { el: b, inputs: [b], sync(e) { b.setAttribute('aria-label', `${label} ${nameOf(v, e)}`); } };
  }

  function segCtl(v, items) {
    const wrap = h('div', { class: 'seg', role: 'group' });
    const btns = items.map((it) => {
      const b = h('button', { type: 'button', class: 'btn' }, icon(it.icon), h('span', { text: it.label }));
      b.addEventListener('click', () => { if (!v.busy) run(v, it.action, {}, b); });
      wrap.append(b);
      return [it, b];
    });
    return { el: wrap, inputs: btns.map((x) => x[1]), sync(e) {
      wrap.setAttribute('aria-label', nameOf(v, e));
      for (const [it, b] of btns) {
        b.classList.toggle('current', !!(it.current && it.current(e)));
        b.setAttribute('aria-label', `${it.label} ${nameOf(v, e)}`);
      }
    } };
  }

  function sliderCtl(v, o) {
    const id = uid();
    const out = h('output', { class: 'val', for: id });
    const input = h('input', { type: 'range', id, min: o.min, max: o.max, step: o.step, class: 'range' });
    const wrap = h('div', { class: 'slider' },
      h('div', { class: 'slider-head' }, h('label', { for: id, text: o.label }), out), input);
    let editing = false, timer = 0, queued = null;
    const paint = () => {
      const p = ((Number(input.value) - o.min) / ((o.max - o.min) || 1)) * 100;
      input.style.setProperty('--p', `${Math.min(100, Math.max(0, p))}%`);
    };
    const flush = async () => {
      if (v.busy) { queued = true; return; }
      const val = Number(input.value);
      const [a, data] = o.send(val);
      await run(v, a, data, wrap);
      if (queued) { queued = null; if (Number(input.value) !== val) { flush(); return; } }
      editing = false;
      syncControls(v);
    };
    input.addEventListener('input', () => { editing = true; out.textContent = o.fmt(Number(input.value)); paint(); });
    // "change" fires on release (and per key press); a short wait groups key presses.
    input.addEventListener('change', () => { editing = true; clearTimeout(timer); timer = setTimeout(flush, 250); });
    return { el: wrap, inputs: [input], sync(e) {
      input.setAttribute('aria-label', tr("page.label_of_nameof", { label: o.label, name: nameOf(v, e) }));
      if (editing) return;
      const val = o.get(e);
      if (val == null) { input.value = String(o.min); out.textContent = o.empty || '—'; }
      else { input.value = String(val); out.textContent = o.fmt(val); }
      paint();
    } };
  }

  function selectCtl(v, label, getOpts, getVal, send, fmt) {
    const id = uid();
    const sel = h('select', { id, class: 'sel' });
    const wrap = h('div', { class: 'field' }, h('label', { for: id, text: label }), h('div', { class: 'sel-wrap' }, sel));
    let optsKey = '';
    sel.addEventListener('change', () => { const [a, data] = send(sel.value); run(v, a, data, wrap); });
    return { el: wrap, inputs: [sel], sync(e) {
      const opts = (getOpts(e) || []).map(String);
      const k = opts.join('\u0000');
      if (k !== optsKey) {
        optsKey = k;
        sel.replaceChildren(...opts.map((o) => { const op = document.createElement('option'); op.value = o; op.textContent = fmt ? fmt(o) : o; return op; }));
      }
      const cur = String(getVal(e));
      if (!opts.includes(cur)) {
        const op = document.createElement('option'); op.value = cur; op.textContent = cap(cur); op.disabled = true;
        sel.prepend(op); optsKey = '';
      }
      sel.value = cur;
    } };
  }

  // The controls are DATA (controls.py on the server, one table per domain,
  // read off what Home Assistant says about the device and narrowed by the share).
  // Nothing below branches on the domain; a new device type is a new table entry.
  function readVal(e, r) {
    if (!r) return null;
    if (r.when === 'on' && e.state !== 'on') return null;
    const x = r.state ? e.state : (e.attributes || {})[r.attr];
    if (x == null || typeof x === 'boolean' || Array.isArray(x)) return x;
    const n = Number(x);
    if (!Number.isFinite(n)) return x;
    let out = r.scale ? Math.round(n * r.scale) : n;
    if (r.min != null) out = Math.max(r.min, out);
    return out;
  }

  function thermostatCtl(v, d) {
    // One stepper for a single target, two for heat / cool. Which shows is decided
    // by the device's own state on every sync, because a mode change swaps them.
    const mk = (label) => {
      const val = h('span', { class: 'target-val' });
      const box = h('div', { class: 'target', 'aria-live': 'polite' }, h('span', { class: 'target-label', text: label }), val);
      const minus = h('button', { type: 'button', class: 'round' }, icon('minus'));
      const plus = h('button', { type: 'button', class: 'round' }, icon('plus'));
      return { val, box, minus, plus, row: h('div', { class: 'climate' }, minus, box, plus), pending: null };
    };
    const one = mk(tr("page.set_to")), lo = mk(tr("page.heat_to")), hi = mk(tr("page.cool_to"));
    const rows = [[one, 'temperature', tr("page.target_temperature")], [lo, 'target_temp_low', tr("page.heating_target")],
      [hi, 'target_temp_high', tr("page.cooling_target")]];
    const wrap = h('div', { class: 'thermo-ctl' }, one.row, lo.row, hi.row);
    let timer = 0;
    const show = (s, t) => { s.val.textContent = t == null ? '—' : `${fmtNum(t)}${d.unit || '°'}`; };
    const cur = (e, key) => { const n = Number((e.attributes || {})[key]); return (e.attributes || {})[key] != null && Number.isFinite(n) ? n : null; };
    const range = (e) => cur(e, 'temperature') == null && cur(e, 'target_temp_low') != null && cur(e, 'target_temp_high') != null;
    function bump(s, key, dir) {
      if (v.busy || !d.action) return;
      const e = S.ents.get(v.eid);
      const base = s.pending != null ? s.pending : cur(e, key);
      if (base == null) return;
      const st = Number(d.step) || 0.5;
      let next = Math.round((base + dir * st) / st) * st;
      next = Math.min(d.max, Math.max(d.min, next));
      s.pending = Math.round(next * 100) / 100;
      show(s, s.pending);
      clearTimeout(timer);
      timer = setTimeout(send, 800); // wait for the taps to settle, then send once
    }
    async function send() {
      const e = S.ents.get(v.eid);
      const data = range(e)
        ? { target_temp_low: lo.pending != null ? lo.pending : cur(e, 'target_temp_low'),
            target_temp_high: hi.pending != null ? hi.pending : cur(e, 'target_temp_high') }
        : { temperature: one.pending };
      await run(v, d.action, data, wrap);
      one.pending = lo.pending = hi.pending = null;
      syncControls(v);
    }
    for (const [s, key] of rows) {
      s.minus.addEventListener('click', () => bump(s, key, -1));
      s.plus.addEventListener('click', () => bump(s, key, 1));
      if (!d.action) s.row.replaceChildren(s.box);
    }
    const inputs = d.action ? rows.flatMap(([s]) => [s.minus, s.plus]) : [];
    return { el: wrap, inputs, sync(e) {
      const r = range(e);
      one.row.hidden = r; lo.row.hidden = !r; hi.row.hidden = !r;
      for (const [s, key, what] of rows) {
        s.minus.setAttribute('aria-label', tr("page.lower_what_of_nameof", { what, name: nameOf(v, e) }));
        s.plus.setAttribute('aria-label', tr("page.raise_what_of_nameof", { what, name: nameOf(v, e) }));
        if (s.pending != null) continue;
        const t = cur(e, key);
        show(s, t);
        s.minus.disabled = t == null || t <= d.min;
        s.plus.disabled = t == null || t >= d.max;
      }
    } };
  }

  const HUES = [0, 30, 55, 120, 180, 220, 275, 320];
  function hueCtl(v, d) {
    const id = uid();
    const input = h('input', { type: 'range', id, min: 0, max: 359, step: 1, class: 'range hue' });
    let editing = false;
    async function send(hu, el) {
      editing = true;
      await run(v, d.action, { [d.key]: [hu, 100] }, el);
      editing = false;
      syncControls(v);
    }
    const dots = HUES.map((hu) => {
      const b = h('button', { type: 'button', class: 'swatch' });
      b.style.setProperty('--sw', `hsl(${hu} 100% 50%)`);
      b.addEventListener('click', () => { if (!v.busy) { input.value = String(hu); send(hu, b); } });
      return [hu, b];
    });
    const wrap = h('div', { class: 'slider hue-ctl' },
      h('div', { class: 'slider-head' }, h('label', { for: id, text: d.label }),
        h('div', { class: 'swatches' }, dots.map((x) => x[1]))), input);
    input.addEventListener('input', () => { editing = true; });
    input.addEventListener('change', () => { if (!v.busy) send(Number(input.value), wrap); });
    return { el: wrap, inputs: [input, ...dots.map((x) => x[1])], sync(e) {
      input.setAttribute('aria-label', tr("page.label_of_nameof", { label: d.label, name: nameOf(v, e) }));
      for (const [hu, b] of dots) b.setAttribute('aria-label', tr("page.label_hue_hu_for_nameof", { label: d.label, hue: hu, name: nameOf(v, e) }));
      if (editing) return;
      const hs = readVal(e, d.read);
      const hu = Array.isArray(hs) && Number.isFinite(Number(hs[0])) ? Number(hs[0]) : null;
      if (hu != null) input.value = String(Math.round(hu));
      for (const [x, b] of dots) b.classList.toggle('current', hu != null && Math.abs(((hu - x + 540) % 360) - 180) < 12);
    } };
  }

  function buildControls(v, e) {
    const A = new Set(e.actions || []);
    const add = (c) => { v.controls.push(c); return c.el; };
    let inline = null;
    const below = [];
    if (SWITCHY.has(e.domain) && (A.has('turn_on') || A.has('toggle'))) inline = add(switchCtl(v));
    for (const d of e.controls || []) {
      if (!d) continue;
      if (d.kind === 'press') { inline = add(pressCtl(v, d.action, d.label)); continue; }
      if (d.kind === 'seg') {
        below.push(add(segCtl(v, d.items.map((it) => ({ action: it.action, label: it.label, icon: it.icon,
          current: it.current ? (x) => x.state === it.current : null })))));
      } else if (d.kind === 'slider') {
        const ss = d.send_scale || 1;
        const sl = sliderCtl(v, { label: d.label, min: d.min, max: d.max, step: d.step, empty: d.empty,
          get: (x) => { const r = readVal(x, d.read); return typeof r === 'number' ? r : null; },
          fmt: (n) => withUnit(n, d.unit), send: (n) => [d.action, { [d.key]: Math.round(n * ss * 1000) / 1000 }] });
        if (d.paint) sl.el.classList.add(`paint-${d.paint}`);
        below.push(add(sl));
      } else if (d.kind === 'select') {
        below.push(add(selectCtl(v, d.label, (x) => (x.attributes || {})[d.options_attr], (x) => readVal(x, d.read),
          (o) => [d.action, { [d.key]: o }], (o) => (d.labels && d.labels[o]) || cap(o))));
      } else if (d.kind === 'thermostat') {
        below.push(add(thermostatCtl(v, d)));
      } else if (d.kind === 'hue') {
        below.push(add(hueCtl(v, d)));
      }
    }
    return { inline, below: below.length ? h('div', { class: 'controls' }, below) : null };
  }

  function syncControls(v) {
    const e = S.ents.get(v.eid);
    if (e && !v.busy) for (const c of v.controls) c.sync(e);
  }

  // ---------------------------------------------------------------- views
  function makeView(eid, variant, nameOverride) {
    const e = S.ents.get(eid);
    const v = { eid, variant, nameOverride: nameOverride || null, busy: false, controls: [], ent: e, iconKey: '' };
    v.ico = h('span', { class: 'ico', 'aria-hidden': 'true' });
    v.name = h('span', { class: 'name' });
    v.state = h('span', { class: 'state' });
    // Restored from a backup: the owner holds control until they confirm the share.
    const paused = !!e.paused || !!(S.info && S.info.paused && e.access === 'control');
    const controllable = !paused && e.access === 'control' && (e.actions || []).length > 0;

    if (variant === 'chip') {
      v.pa = controllable ? primaryAction(e) : null;
      const kids = [v.ico, h('span', { class: 'chip-txt' }, v.name, v.state)];
      if (v.pa) {
        v.root = h('button', { type: 'button', class: 'chip tap' }, kids);
        v.root.addEventListener('click', () => {
          const cur = S.ents.get(eid);
          const pa = cur && primaryAction(cur);
          if (pa) run(v, pa.action, {}, v.root);
        });
        v.controls.push({ el: v.root, inputs: [v.root], sync() {} });
      } else {
        v.root = h('div', { class: 'chip' }, kids);
      }
    } else {
      v.ago = h('span', { class: 'ago' });
      const txt = h('div', { class: 'txt' }, v.name, v.state);
      const meta = h('div', { class: 'meta-line' }, v.ago);
      if (!controllable && e.access !== 'control' && e.access !== 'talk' && e.access !== 'announce') {   // talk / announce: you act through the live view or the Speak box
        const ro = h('span', { class: 'ro' }, icon('eye'));
        if (!S.viewOnlyHinted) { ro.append(h('span', { text: tr("page.view_only") })); S.viewOnlyHinted = true; }
        else ro.append(h('span', { class: 'sr', text: tr("page.view_only") }));
        meta.append(ro);
      }
      txt.append(meta);
      // What the owner limited, said once, plainly.
      if (e.clamp && e.clamp.temperature) meta.append(h('span', { class: 'lim', text: tr("page.temperature_temperature2_allowed", { low: e.clamp.temperature[0], high: e.clamp.temperature[1] }) }));
      if (e.confirm) meta.append(h('span', { class: 'lim', text: tr("page.asks_for_your_code") }));
      if (paused) meta.append(h('span', { class: 'lim', text: tr("page.paused_note") }));
      if (e.stats && Array.isArray(e.stats.buckets)) {
        const b = e.stats.buckets[e.stats.buckets.length - 1];
        meta.append(h('span', { class: 'lim', text: b ? tr("page.last_hour_min_max", { min: b.min, max: b.max }) : tr("page.hourly_summaries_only") }));
      }
      const ctl = controllable ? buildControls(v, e) : { inline: null, below: null };
      v.root = h(variant === 'tile' ? 'article' : 'div',
        { class: `${variant}${controllable ? ' can' : ' readonly'}${e.domain === 'climate' ? ' thermostat' : ''}` },
        h('div', { class: 'top' }, v.ico, txt, ctl.inline), ctl.below,
        e.domain === 'camera' && variant === 'tile' ? cameraBox(eid) : null);
    }
    if (!S.views.has(eid)) S.views.set(eid, []);
    S.views.get(eid).push(v);
    updateView(v, e);
    return v.root;
  }

  function updateView(v, e) {
    v.ent = e;
    const name = nameOf(v, e);
    const st = humanState(e);
    // A camera tile shows its picture or live view; "Idle · updated 38 min ago" above it only adds noise.
    const pictureSays = e.domain === 'camera' && v.variant === 'tile';
    v.name.textContent = name;
    v.state.textContent = pictureSays ? '' : st;
    v.root.dataset.tone = tone(e);
    const ik = iconFor(e);
    if (ik !== v.iconKey) { v.iconKey = ik; v.ico.replaceChildren(icon(ik)); }
    if (v.ago) { v.ago.textContent = pictureSays ? '' : agoText(e.last_changed); v.ago.dataset.t = pictureSays ? '' : (e.last_changed || ''); }
    if (v.variant === 'chip') {
      const ago = agoText(e.last_changed);
      v.root.title = ago ? `${name}: ${st}, ${ago}` : `${name}: ${st}`;
      if (v.pa) {
        const pa = primaryAction(e);
        v.root.setAttribute('aria-label', pa ? `${name}, ${st}. ${pa.label}` : `${name}, ${st}`);
      }
    }
    if (v.root.tagName === 'ARTICLE') v.root.setAttribute('aria-label', name);
    if (!v.busy) for (const c of v.controls) c.sync(e);
  }

  function applyEntity(e, fromAct) {
    if (!e || typeof e.entity_id !== 'string') return;
    e.attributes = e.attributes && typeof e.attributes === 'object' ? e.attributes : {};
    e.actions = Array.isArray(e.actions) ? e.actions : [];
    const prev = S.ents.get(e.entity_id);
    // The act reply is built without the share's own label for the entity;
    // keep the name the page already shows.
    if (fromAct && prev && prev.attributes.friendly_name) e.attributes.friendly_name = prev.attributes.friendly_name;
    S.ents.set(e.entity_id, e);
    deviceReported(e);
    // Paused or confirmed since the page drew it: controls come or go, so draw again.
    if (prev && !!prev.paused !== !!e.paused) { refresh(); return; }
    for (const v of S.views.get(e.entity_id) || []) updateView(v, e);
  }

  // ---------------------------------------------------------------- page
  function renderHeader(info) {
    const pillTxt = h('span');
    const pill = h('span', { class: 'pill' }, icon('clock'), pillTxt);
    S.pill = { el: pill, txt: pillTxt };
    const meta = h('div', { class: 'hd-meta' }, pill);
    if (info.every) {
      const pace = { 5: tr("page.every_5_s"), 30: tr("page.every_30_s"), 60: tr("page.every_minute"), 300: tr("page.every_5_minutes") }[info.every];
      if (pace) meta.append(h('span', { class: 'opens', text: tr("page.updates_pace", { pace }) }));
    }
    if (typeof info.opens_left === 'number') {
      const n = info.opens_left;
      meta.append(h('span', { class: 'opens', text: n === 1 ? tr("page.n1_open_left") : tr("page.n_opens_left", { n }) }));
    }
    updatePill();
    const who = S.session && S.who ? h('p', { class: 'hd-who' },
      h('span', { class: 'who-name' }, tr("page.signed_in_as"), h('strong', { text: S.who })),
      h('button', { type: 'button', class: 'linkbtn', text: tr("page.sign_out"), onclick: (ev) => signOut(ev.currentTarget) })) : null;
    return h('header', { class: 'hd' },
      h('h1', { class: 'hd-title', text: info.label || tr("page.shared_with_you") }),
      h('p', { class: 'hd-from', text: tr("page.from_home", { home: info.home || tr("page.home_fallback") }) }),
      meta, who);
  }

  function updatePill() {
    if (!S.pill || !S.info) return;
    const u = untilText(S.info.until);
    S.pill.txt.textContent = u.text;
    S.pill.el.classList.toggle('soon', !!u.soon);
    S.pill.el.setAttribute('aria-label', S.info.until ? tr("page.shared_text", { text: u.text }) : tr("page.shared_with_no_end_date"));
  }

  function renderCard(card, used) {
    if (!card || typeof card !== 'object') return null;
    const ids = (Array.isArray(card.entities) ? card.entities : []).filter((x) => S.ents.has(x));
    const title = typeof card.title === 'string' && card.title ? card.title : null;
    ids.forEach((x) => used.add(x));
    if (card.type === 'heading') return title ? h('h2', { class: 'section', text: title }) : null;
    if (!ids.length) return null;
    if (card.type === 'entities') {
      return h('section', { class: 'group' }, title && h('h3', { class: 'group-title', text: title }),
        h('div', { class: 'rows' }, ids.map((x) => makeView(x, 'row'))));
    }
    if (card.type === 'glance') {
      return h('section', { class: 'glance' }, title && h('h3', { class: 'group-title', text: title }),
        h('div', { class: 'chips' }, ids.map((x) => makeView(x, 'chip'))));
    }
    // tile, button, thermostat, and anything new: one large card per entity
    const frag = document.createDocumentFragment();
    ids.forEach((x) => frag.append(makeView(x, 'tile', ids.length === 1 ? title : null)));
    return frag;
  }

  function render(info) {
    S.views.clear();
    S.viewOnlyHinted = false;
    document.title = info.label || 'Xenia';
    const used = new Set();
    const body = h('div', { class: 'cards' });
    const layout = Array.isArray(info.layout) && info.layout.length ? info.layout
      : [...S.ents.keys()].map((x) => ({ type: 'tile', title: null, entities: [x] }));
    for (const card of layout) {
      const n = renderCard(card, used);
      if (n) body.append(n);
    }
    const rest = [...S.ents.keys()].filter((x) => !used.has(x));
    if (rest.length) {
      body.append(h('h2', { class: 'section', text: tr("page.also_shared") }));
      rest.forEach((x) => body.append(makeView(x, 'tile')));
    }
    if (info.paused) body.prepend(h('p', { class: 'opens-on', role: 'status', 'data-paused': '', text: tr("page.controls_are_paused_by_the_owner") }));
    if (info.opens_on) body.prepend(h('p', { class: 'opens-on', text: tr("page.controls_work_only_while_label_is", { label: info.opens_on.label, state: info.opens_on.state }) }));
    if (Array.isArray(info.credentials) && info.credentials.length) {
      body.prepend(...info.credentials.map(wifiCard));
    }
    if (!S.ents.size) body.append(h('p', { class: 'empty', text: tr("page.nothing_is_shared_here_right_now") }));
    // announce-seam: "Speak to the house" (announce.js) when this share lets them speak on a speaker.
    if (window.XeniaAnnounce) { const ab = window.XeniaAnnounce.box({ ents: S.ents, url: apiUrl, init: apiInit, toast, refuse: refusalScreen }); if (ab) body.prepend(ab); }
    app.replaceChildren(renderHeader(info), body);
    app.removeAttribute('aria-busy');
    // push-seam: "Notify me" (push.js) adds itself below the cards.
    if (window.XeniaPush) window.XeniaPush.page(app, info, { id: S.id, url: apiUrl, init: apiInit, who: S.who });
  }

  function tick() {
    if (S.stopped || !S.info) return;
    updatePill();
    for (const el of app.querySelectorAll('.ago')) el.textContent = agoText(el.dataset.t);
    if (S.info.until && Date.parse(S.info.until) <= Date.now()) showScreen('ended', '');
  }

  // ------------------------------------------------------------ live feed
  const stream = { ac: null, attempt: 0, timer: 0, waiting: false, live: false };

  function stopStream() {
    clearTimeout(stream.timer);
    stream.waiting = false;
    if (stream.ac) { stream.ac.abort(); stream.ac = null; }
  }

  function scheduleReconnect() {
    if (S.stopped) return;
    stream.live = false;
    netEl.hidden = false;
    const delay = Math.min(30000, 2000 * 2 ** stream.attempt);
    stream.attempt += 1;
    stream.waiting = true;
    clearTimeout(stream.timer);
    stream.timer = setTimeout(() => { stream.waiting = false; connect(); }, delay);
  }

  function reconnectNow() {
    if (S.stopped || !S.info || stream.live) return;
    if (stream.waiting) { clearTimeout(stream.timer); stream.waiting = false; connect(); }
  }

  function onEvent(name, raw) {
    let data;
    try { data = JSON.parse(raw); } catch { return; }
    if (window.XeniaIntercom && window.XeniaIntercom.event(name, data)) return; // intercom-seam: ring, live_end
    if (name === 'hello') {
      if (data && Array.isArray(data.entities)) data.entities.forEach((x) => applyEntity(x));
    } else if (name === 'state') {
      applyEntity(data);
    } else if (name === 'changed') {
      refresh();
    } else if (name === 'end') {
      const say = data && typeof data.say === 'string' ? data.say : '';
      const code = data && data.code;
      if (code === 'sign_in' || code === 'signed_out') { forgetSession(); showSignIn(say); return; }
      forgetKey();
      showScreen('ended', say);
    }
  }

  // The owner edited the share: read it again (not a new open) and redraw.
  async function refresh() {
    if (S.stopped) return;
    if (S.refreshing) { S.refreshAgain = true; return; }
    S.refreshing = true;
    try {
      const r = await api('/state');
      if (S.stopped) return;
      if (r.net) { toast(tr("page.this_share_was_changed_reload_the")); return; }
      if (r.status !== 200 || !r.body.ok) { refusalScreen(r.status, r.body); return; }
      const before = [...S.ents.keys()].sort().join('\u0000');
      setInfo(r.body);
      const y = window.scrollY;
      render(r.body);
      window.scrollTo(0, y);
      // A new set of devices needs a fresh stream so their changes come live.
      if ([...S.ents.keys()].sort().join('\u0000') !== before) connect();
    } finally {
      S.refreshing = false;
      if (S.refreshAgain) { S.refreshAgain = false; refresh(); }
    }
  }

  async function connect() {
    if (S.stopped) return;
    if (stream.ac) stream.ac.abort();
    const ac = new AbortController();
    stream.ac = ac;
    let dog = 0, dogFired = false;
    // The server sends a heartbeat every 25 s; silence for longer means a dead line.
    const kick = () => { clearTimeout(dog); dog = setTimeout(() => { dogFired = true; ac.abort(); }, 65000); };
    try {
      kick();
      const res = await fetch(apiUrl('/events'), apiInit('GET', undefined, ac.signal));
      if (!res.ok) {
        let body = {};
        try { body = await res.json(); } catch { /* ignore */ }
        if (refusalScreen(res.status, body || {}, true)) return;
        if (body && body.code === 'full') stream.attempt = Math.max(stream.attempt, 4);   // wait ~30 s
        throw new Error('events ' + res.status);
      }
      if (!res.body || !res.body.getReader) throw new Error('no stream');
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '', evName = '', evData = [];
      stream.live = true;
      stream.attempt = 0;
      netEl.hidden = true;
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        kick();
        buf += dec.decode(value, { stream: true });
        for (;;) {
          const m = /\r\n|\r|\n/.exec(buf);
          if (!m) break;
          if (m[0] === '\r' && m.index === buf.length - 1) break; // maybe half of \r\n
          const line = buf.slice(0, m.index);
          buf = buf.slice(m.index + m[0].length);
          if (line === '') {
            if (evData.length) onEvent(evName || 'message', evData.join('\n'));
            evName = ''; evData = [];
            if (S.stopped) { ac.abort(); return; }
          } else if (line[0] !== ':') {
            const c = line.indexOf(':');
            const field = c < 0 ? line : line.slice(0, c);
            let val = c < 0 ? '' : line.slice(c + 1);
            if (val[0] === ' ') val = val.slice(1);
            if (field === 'event') evName = val;
            else if (field === 'data') evData.push(val);
          }
        }
      }
    } catch {
      /* dropped, aborted or refused: handled below */
    } finally {
      clearTimeout(dog);
    }
    if (stream.ac !== ac) return; // replaced or stopped on purpose
    stream.ac = null;
    stream.live = false;
    if (!S.stopped && (dogFired || !ac.signal.aborted)) scheduleReconnect();
  }

  // ---------------------------------------------------------------- start
  const retryLoad = () => { showLoading(); load(); };

  // hello first: it says whether this share asks for a sign-in code, and
  // whether the stored session (sent as X-Scifx-Session) is still good.
  async function load() {
    S.session = readSession();
    const r = await api('/hello');
    if (r.net) { showScreen('offline', '', retryLoad); return; }
    if (r.status === 200 && r.body.ok) {
      S.hello = r.body;
      const active = typeof r.body.status !== 'string' || r.body.status === 'active';
      if (r.body.auth && active && !r.body.signed_in_as) {
        forgetSession();
        showSignIn('');
        return;
      }
      S.who = r.body.signed_in_as || null;
      if (!r.body.auth) S.who = null;
    } else {
      if (!refusalScreen(r.status, r.body || {})) showScreen('error', '', retryLoad);
      return;
    }
    loadState();
  }

  function setInfo(body) {
    S.info = body;
    S.hello = body; // /state carries the hello fields too, and is newer
    if (typeof body.signed_in_as === 'string' && body.signed_in_as) S.who = body.signed_in_as;
    S.ents.clear();
    for (const e of Array.isArray(body.entities) ? body.entities : []) {
      if (e && typeof e.entity_id === 'string') {
        e.attributes = e.attributes && typeof e.attributes === 'object' ? e.attributes : {};
        e.actions = Array.isArray(e.actions) ? e.actions : [];
        S.ents.set(e.entity_id, e);
      }
    }
  }

  async function loadState() {
    let opened = false;
    try { opened = sessionStorage.getItem('xenia:' + S.id + ':opened') === '1'; } catch { /* ignore */ }
    // push-seam: a page opened from a tapped notification is the same phone coming
    // back (push.js resume): it gets its pass without counting another open.
    if (!opened && window.XeniaPush && window.XeniaPush.resume) {
      const got = await window.XeniaPush.resume({ url: apiUrl, init: apiInit });
      if (got) { savePass(got.pass); opened = true; }
    }
    // One "open" per visit: a reload in the same tab does not count again.
    let r = await api(opened ? '/state' : '/state?open=1');
    if (opened && r.status === 403 && r.body && r.body.code === 'open_first') {
      savePass(null);                     // the pass was dropped: this counts as a new open
      r = await api('/state?open=1');
    }
    if (r.net) { showScreen('offline', '', retryLoad); return; }
    if (r.status !== 200 || !r.body.ok) {
      if (!refusalScreen(r.status, r.body)) showScreen('error', '', retryLoad);
      return;
    }
    try { sessionStorage.setItem('xenia:' + S.id + ':opened', '1'); } catch { /* ignore */ }
    if (r.body.pass) savePass(r.body.pass);
    S.stopped = false;
    setInfo(r.body);
    render(r.body);
    connect();
  }

  function showLoading() {
    app.setAttribute('aria-busy', 'true');
    app.replaceChildren(h('div', { class: 'skeleton', 'aria-label': tr("page.loading") },
      ['sk-title', 'sk-line', 'sk-pill', 'sk-card', 'sk-card', 'sk-card short'].map((c) => h('div', { class: `sk ${c}` }))));
  }

  function start() {
    // Pasting the full link into a tab already on this page only changes the
    // #fragment, which does not reload: store the new secret and start over.
    window.addEventListener('hashchange', () => {
      if (/[#&]k=/.test(location.hash)) { readCreds(); location.reload(); }
    });
    const { id, key } = readCreds();
    S.id = id;
    S.key = key;
    if (!id || !key) { S.stopped = true; showScreen('incomplete', ''); return; }
    load();
    setInterval(tick, 30000);
    window.addEventListener('online', () => {
      if (!S.info && !S.stopped && app.querySelector('.screen')) { showLoading(); load(); } else reconnectNow();
    });
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') { tick(); reconnectNow(); }
    });
  }

  start();
})();
