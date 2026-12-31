/* Xenia: "Speak to the house" on the share page. Plain ES2020, no build step.
 * Loaded before share.js; share.js calls in through one hook (marked announce-seam there):
 *   XeniaAnnounce.box(helpers)   when it draws the page; returns the box, or null
 * helpers: { ents (Map of the share's entities), url(path), init(method, body), toast(msg),
 *            refuse(status, body) (share.js's refusal screens) }
 * A typed message or a recording goes to the home; the home decides who may speak where,
 * says the person's name first, and plays it on the speakers. Nothing is played here.
 * Server text reaches the screen through textContent only. */
'use strict';

(() => {
  const tr = window.XeniaI18n.t;   // the words, in the reader's language (i18n.js)
  const CSS = `
.ann [hidden] { display: none !important; }
.ann-title { font-weight: 650; font-size: 17px; margin: 0 0 10px; }
.ann-speakers { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.ann-spk { border: 1px solid var(--line, #e6e2da); background: var(--surface-2, #efece6); color: var(--text, #1f1d1a);
  border-radius: 999px; padding: 8px 14px; font: inherit; font-size: 15px; cursor: pointer; min-height: 40px; }
.ann-spk[aria-pressed="true"] { background: var(--accent-soft, #dcefe9); border-color: var(--accent, #2e7d6b); color: var(--accent, #2e7d6b); font-weight: 600; }
.ann-spk:disabled { opacity: .5; cursor: default; }
.ann-mode { display: flex; gap: 0; margin-bottom: 10px; border: 1px solid var(--line, #e6e2da); border-radius: 12px; overflow: hidden; }
.ann-mode button { flex: 1; border: 0; background: transparent; color: var(--text, #1f1d1a); font: inherit; font-size: 15px; padding: 9px; cursor: pointer; }
.ann-mode button[aria-pressed="true"] { background: var(--accent-soft, #dcefe9); color: var(--accent, #2e7d6b); font-weight: 600; }
.ann-text { width: 100%; box-sizing: border-box; min-height: 84px; resize: vertical; font: inherit; font-size: 16px;
  padding: 10px 12px; border-radius: 12px; border: 1px solid var(--line, #e6e2da); background: var(--surface, #fff); color: var(--text, #1f1d1a); }
.ann-row { display: flex; align-items: center; gap: 8px; margin-top: 8px; flex-wrap: wrap; }
.ann-row .btn { flex: 1 1 auto; }
.ann .btn:disabled { opacity: .45; cursor: default; }
.ann-count { font-size: 13px; color: var(--muted, #6b665d); margin-left: auto; }
.ann-rec { width: 100%; min-height: 64px; font-size: 17px; touch-action: none; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
.ann-rec.on { background: var(--alert, #c2443a); border-color: var(--alert, #c2443a); color: #fff; }
.ann-timer { font-variant-numeric: tabular-nums; font-size: 15px; color: var(--muted, #6b665d); text-align: center; margin-top: 6px; }
.ann-note { font-size: 13.5px; color: var(--muted, #6b665d); margin: 8px 0 0; }
.ann-status { font-size: 14.5px; margin: 10px 0 0; }
.ann-status.bad { color: var(--alert, #c2443a); }
`;
  const PREFER = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4', 'audio/webm'];
  const TAP_MS = 350;        // shorter than this: a tap (tap again to stop); longer: hold, release to stop

  // One controller per page, kept across redraws so a draft or a recording survives an edit of the share.
  const A = {
    helpers: null, box: null, info: null, loading: false, sel: new Set(['all']), mode: 'text',
    rec: null, chunks: [], stream: null, blob: null, secs: 0, t0: 0, timer: 0, recState: 'idle', pressAt: 0,
    sending: false, waitUntil: 0, waitTimer: 0, ids: '',
  };

  function h(tag, props, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'text') n.textContent = v;
      else if (k === 'class') n.className = v;
      else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? '' : String(v));
    }
    for (const c of kids.flat()) if (c) n.append(c);
    return n;
  }

  function addStyle() {
    if (document.getElementById('ann-style')) return;
    const s = document.createElement('style');
    s.id = 'ann-style';
    s.textContent = CSS;
    document.head.append(s);
  }

  const canRecord = () => !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  const fmt = (s) => `0:${String(Math.max(0, Math.floor(s))).padStart(2, '0')}`;
  const sayOf = (b, fallback) => (b && typeof b.say === 'string' && b.say ? b.say : fallback);

  async function call(path, init) {
    let res;
    try { res = await fetch(A.helpers.url(path), init); } catch { return { net: true, status: 0, body: {} }; }
    let b = null;
    try { b = await res.json(); } catch { /* not JSON */ }
    return { net: false, status: res.status, body: b && typeof b === 'object' ? b : {} };
  }

  // ------------------------------------------------------------ building the box
  function build() {
    const els = {};
    els.title = h('h2', { class: 'ann-title', text: tr("page_announce.speak_to_the_house") });
    els.speakers = h('div', { class: 'ann-speakers', role: 'group', 'aria-label': tr("page_announce.speakers") });
    els.typeBtn = h('button', { type: 'button', 'aria-pressed': 'true', text: tr("page_announce.type"), onclick: () => setMode('text') });
    els.recBtnMode = h('button', { type: 'button', 'aria-pressed': 'false', text: tr("page_announce.record"), onclick: () => setMode('voice') });
    els.mode = h('div', { class: 'ann-mode', role: 'group', 'aria-label': tr("page_announce.message") }, els.typeBtn, els.recBtnMode);
    els.text = h('textarea', { class: 'ann-text', maxlength: '200', rows: '3', 'aria-label': tr("page_announce.message"), placeholder: tr("page_announce.type_a_short_message") });
    els.count = h('span', { class: 'ann-count', text: '0/200' });
    els.sendText = h('button', { type: 'button', class: 'btn primary', text: tr("page_announce.send"), onclick: sendText });
    els.textPane = h('div', { class: 'ann-pane' }, els.text, h('div', { class: 'ann-row' }, els.sendText, els.count));
    els.text.addEventListener('input', () => { paint(); });
    els.rec = h('button', { type: 'button', class: 'btn ann-rec', text: tr("page_announce.hold_to_record") });
    els.rec.addEventListener('pointerdown', onPress);
    els.rec.addEventListener('pointerup', onRelease);
    els.rec.addEventListener('pointercancel', onRelease);
    els.rec.addEventListener('contextmenu', (ev) => ev.preventDefault());
    els.rec.addEventListener('keydown', (ev) => { if (ev.key === ' ' || ev.key === 'Enter') { ev.preventDefault(); if (A.recState === 'recording') stopRec(); else startRec(); } });
    els.timer = h('div', { class: 'ann-timer', 'aria-live': 'off' });
    els.sendVoice = h('button', { type: 'button', class: 'btn primary', text: tr("page_announce.send"), onclick: sendVoice });
    els.again = h('button', { type: 'button', class: 'btn', text: tr("page_announce.record_again"), onclick: () => { if (Date.now() < (A.guardUntil || 0)) return; dropRecording(); paint(); } });
    els.doneRow = h('div', { class: 'ann-row' }, els.sendVoice, els.again);
    els.voicePane = h('div', { class: 'ann-pane' }, els.rec, els.timer, els.doneRow);
    els.note = h('p', { class: 'ann-note' });
    els.status = h('p', { class: 'ann-status', role: 'status', 'aria-live': 'polite' });
    els.root = h('section', { class: 'tile ann', 'aria-label': tr("page_announce.speak_to_the_house") },
      els.title, els.speakers, els.mode, els.textPane, els.voicePane, els.note, els.status);
    return els;
  }

  function speakerList() {
    if (A.info && Array.isArray(A.info.speakers)) return A.info.speakers;
    return [...A.helpers.ents.values()].filter((e) => e && e.access === 'announce').map((e) => ({
      entity_id: e.entity_id, name: (e.attributes && e.attributes.friendly_name) || e.entity_id, typed: true, voice: false, available: true }));
  }

  function chosen() {
    const all = speakerList().filter((s) => s.typed);
    return A.sel.has('all') ? all : all.filter((s) => A.sel.has(s.entity_id));
  }

  function paintSpeakers() {
    const list = speakerList();
    const btn = (id, label, title) => h('button', { type: 'button', class: 'ann-spk', 'data-id': id, title,
      'aria-pressed': String(A.sel.has(id)), onclick: () => toggle(id) , text: label });
    const kids = [];
    if (list.length > 1) kids.push(btn('all', tr("page_announce.all_speakers")));
    for (const s of list) {
      const b = btn(s.entity_id, s.name, s.typed ? null : tr("page_announce.this_speaker_can_t_take_messages"));
      if (!s.typed) b.disabled = true;
      kids.push(b);
    }
    A.els.speakers.replaceChildren(...kids);
  }

  function toggle(id) {
    if (id === 'all') { A.sel = new Set(['all']); } else {
      A.sel.delete('all');
      if (A.sel.has(id)) A.sel.delete(id); else A.sel.add(id);
      if (!A.sel.size) A.sel.add(speakerList().length > 1 ? 'all' : id);
    }
    paint();
  }

  function setMode(m) { A.mode = m; paint(); }

  function status(text, bad) {
    A.els.status.textContent = text || '';
    A.els.status.classList.toggle('bad', !!bad);
  }

  function paint() {
    if (!A.els) return;
    const e = A.els;
    paintSpeakers();
    const picked = chosen();
    const voiceOk = picked.filter((s) => s.voice);
    const recordable = canRecord() && voiceOk.length > 0;
    const quiet = A.info && A.info.quiet_now;
    const paused = A.info && A.info.paused;
    const wait = Math.max(0, Math.ceil((A.waitUntil - Date.now()) / 1000));
    if (A.mode === 'voice' && !recordable && A.recState === 'idle') A.mode = 'text';
    e.mode.hidden = !recordable && A.mode === 'text';
    e.typeBtn.setAttribute('aria-pressed', String(A.mode === 'text'));
    e.recBtnMode.setAttribute('aria-pressed', String(A.mode === 'voice'));
    e.textPane.hidden = A.mode !== 'text';
    e.voicePane.hidden = A.mode !== 'voice';
    const n = e.text.value.length;
    e.count.textContent = `${n}/200`;
    const blocked = !!(quiet || paused || A.sending || wait > 0 || !picked.length);
    e.sendText.disabled = blocked || !e.text.value.trim();
    e.sendText.textContent = A.sending && A.mode === 'text' ? tr("page_announce.sending") : tr("page_announce.send");
    // the recorder
    const rs = A.recState;
    e.rec.hidden = rs === 'done';
    e.rec.disabled = blocked && rs !== 'recording';
    e.rec.classList.toggle('on', rs === 'recording');
    e.rec.textContent = rs === 'recording' ? (A.tapMode ? tr("page_announce.tap_to_stop") : tr("page_announce.release_to_stop")) : rs === 'starting' ? tr("page_announce.starting") : tr("page_announce.hold_to_record");
    e.rec.setAttribute('aria-pressed', String(rs === 'recording'));
    e.timer.textContent = rs === 'recording' ? `${fmt(A.secs)} / ${fmt(A.info ? A.info.max_s : 20)}` : rs === 'done' ? tr("page_announce.recorded_value", { length: fmt(A.secs) }) : tr("page_announce.hold_or_tap_to_start_and");
    e.doneRow.hidden = rs !== 'done';
    e.sendVoice.disabled = blocked || !voiceOk.length;
    e.sendVoice.textContent = A.sending && A.mode === 'voice' ? tr("page_announce.sending") : tr("page_announce.send");
    // one note: why they can't send now, or which speakers take typed messages only
    let note = '';
    if (paused) note = tr("page_announce.the_owner_has_paused_this_share");
    else if (quiet) note = A.info.quiet_say || tr("page_announce.messages_are_off_right_now");
    else if (wait > 0) note = tr("page_announce.next_message_in_wait_s", { wait });
    else if (!picked.length) note = tr("page_announce.pick_a_speaker");
    else if (A.mode === 'voice' && voiceOk.length < picked.length) {
      const typedOnly = picked.filter((s) => !s.voice).map((s) => s.name);
      note = tr("page_announce.typed_messages_only", { names: typedOnly.join(', '), n: typedOnly.length });
    } else if (!canRecord() && voiceOk.length && A.mode === 'text') {
      note = window.isSecureContext ? '' : tr("page_announce.recording_needs_a_secure_https_address");
    }
    e.note.textContent = note;
    e.note.hidden = !note;
    if (wait > 0 && !A.waitTimer) A.waitTimer = setTimeout(() => { A.waitTimer = 0; paint(); }, 1000);
  }

  // ------------------------------------------------------------ recording
  function pickType() {
    if (!window.MediaRecorder || !MediaRecorder.isTypeSupported) return '';
    return PREFER.find((t) => MediaRecorder.isTypeSupported(t)) || '';
  }

  function onPress(ev) {
    if (ev.button !== undefined && ev.button !== 0) return;
    ev.preventDefault();
    if (A.recState === 'recording') { if (A.tapMode) { A.guardUntil = Date.now() + 700; stopRec(); } return; }
    if (A.recState !== 'idle') return;
    A.pressAt = Date.now();
    A.tapMode = false;
    try { A.els.rec.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
    startRec();
  }

  function onRelease() {
    if (!A.pressAt) return;
    const held = Date.now() - A.pressAt;
    A.pressAt = 0;
    if (held < TAP_MS) { A.tapMode = true; paint(); return; }    // a tap: keep recording until the next tap
    if (A.recState === 'recording' || A.recState === 'starting') stopRec();
  }

  async function startRec() {
    if (!canRecord()) { status(tr("page_announce.recording_needs_a_secure_https_address"), true); return; }
    A.recState = 'starting';
    A.stopWhenStarted = false;
    status('');
    paint();
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch {
      A.recState = 'idle';
      status(tr("page_announce.the_microphone_is_not_available_allow"), true);
      paint();
      return;
    }
    A.stream = stream;
    const type = pickType();
    let rec;
    try {
      rec = new MediaRecorder(stream, type ? { mimeType: type, audioBitsPerSecond: 64000 } : { audioBitsPerSecond: 64000 });
    } catch {
      stopStream();
      A.recState = 'idle';
      status(tr("page_announce.this_browser_can_t_record_here"), true);
      paint();
      return;
    }
    A.rec = rec;
    A.chunks = [];
    rec.ondataavailable = (ev) => { if (ev.data && ev.data.size) A.chunks.push(ev.data); };
    rec.onstop = () => {
      stopStream();
      clearInterval(A.timer);
      const t = rec.mimeType || type || 'audio/webm';
      A.blob = new Blob(A.chunks, { type: t });
      A.rec = null;
      A.recState = A.blob.size && A.secs >= 0.5 ? 'done' : 'idle';
      if (A.recState === 'idle') status(tr("page_announce.that_was_too_short_hold_a"), true);
      paint();
    };
    rec.start(250);
    A.t0 = Date.now();
    A.secs = 0;
    A.recState = 'recording';
    const max = (A.info && A.info.max_s) || 20;
    A.timer = setInterval(() => {
      A.secs = (Date.now() - A.t0) / 1000;
      if (A.secs >= max) stopRec(); else paint();
    }, 200);
    paint();
    if (A.stopWhenStarted) stopRec();
  }

  function stopRec() {
    A.secs = A.t0 ? Math.min((Date.now() - A.t0) / 1000, (A.info && A.info.max_s) || 20) : 0;
    clearInterval(A.timer);
    if (A.rec && A.rec.state !== 'inactive') { try { A.rec.stop(); } catch { /* ignore */ } }
    else if (A.recState === 'starting') A.stopWhenStarted = true;
  }

  function stopStream() {
    if (A.stream) { for (const t of A.stream.getTracks()) t.stop(); A.stream = null; }
  }

  function dropRecording(keepStatus) {
    A.blob = null;
    A.secs = 0;
    A.recState = 'idle';
    if (!keepStatus) status('');
  }

  // ------------------------------------------------------------ sending
  function target() {
    if (A.sel.has('all')) return 'all';
    return [...A.sel];
  }

  function after(r, okText) {
    const b = r.body || {};
    if (r.net) { status(tr("page_announce.no_connection_check_your_internet_and"), true); return false; }
    if (typeof b.wait_s === 'number' && b.wait_s > 0) A.waitUntil = Date.now() + b.wait_s * 1000;
    if (r.status === 200 && b.ok) { status(sayOf(b, okText), false); return true; }
    if ((r.status === 401 || r.status === 410 || (r.status === 404 && ['unknown', 'bad_secret'].includes(b.code))) && A.helpers.refuse) {
      A.helpers.refuse(r.status, b);
      return false;
    }
    if (b.code === 'quiet_hours' && A.info) { A.info.quiet_now = true; A.info.quiet_say = b.say; }
    status(sayOf(b, tr("page_announce.that_did_not_work_try_again")), true);
    return false;
  }

  async function sendText() {
    const text = A.els.text.value.trim();
    if (!text || A.sending) return;
    A.sending = true;
    paint();
    const r = await call('/announce', A.helpers.init('POST', { to: target(), text }));
    A.sending = false;
    if (after(r, tr("page_announce.sent"))) A.els.text.value = '';
    paint();
  }

  async function sendVoice() {
    if (!A.blob || A.sending || Date.now() < (A.guardUntil || 0)) return;   // the tap that stopped the recording is not a Send
    A.sending = true;
    paint();
    const init = A.helpers.init('POST');
    init.headers['Content-Type'] = A.blob.type || 'audio/webm';
    init.body = A.blob;
    const t = target();
    const q = t === 'all' ? 'all' : t.map(encodeURIComponent).join(',');
    const r = await call('/announce/voice?to=' + q, init);
    A.sending = false;
    if (after(r, tr("page_announce.sent"))) dropRecording(true);
    paint();
  }

  // ------------------------------------------------------------ the hook
  async function load() {
    if (A.loading) return;
    A.loading = true;
    const r = await call('/announce', A.helpers.init('GET'));
    A.loading = false;
    if (r.status === 200 && r.body.ok) {
      A.info = r.body;
      if (typeof r.body.wait_s === 'number' && r.body.wait_s > 0) A.waitUntil = Date.now() + r.body.wait_s * 1000;
      const ids = new Set(speakerList().map((s) => s.entity_id));
      for (const id of [...A.sel]) if (id !== 'all' && !ids.has(id)) A.sel.delete(id);
      if (!A.sel.size) A.sel.add('all');
      if (ids.size === 1) A.sel = new Set([[...ids][0]]);
    } else if (r.status === 200 || r.status === 403) {
      A.info = null;
    }
    paint();
  }

  window.XeniaAnnounce = {
    box(helpers) {
      A.helpers = helpers;
      const mine = [...helpers.ents.values()].filter((e) => e && e.access === 'announce').map((e) => e.entity_id).sort();
      if (!mine.length) {
        if (A.recState === 'recording') stopRec();
        A.els = null;
        return null;
      }
      addStyle();
      if (!A.els) A.els = build();
      const ids = mine.join(',');
      if (ids !== A.ids) { A.ids = ids; A.info = null; }
      paint();
      load();
      return A.els.root;
    },
  };
})();
