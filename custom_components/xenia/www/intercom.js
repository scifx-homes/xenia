/* Xenia intercom on the share page: live video, sound, talking back, and the doorbell.
 * Plain ES2020, no build step. Loaded before share.js; share.js calls in through
 * two small hooks (marked intercom-seam there):
 *   XeniaIntercom.camera(eid, box, helpers)  when it draws a camera tile
 *   XeniaIntercom.event(name, data)          for every /events message; true = handled here
 * Video and sound go between this browser and the camera. The home only passes the
 * set-up messages and decides who may watch or talk; it rewrites the offer of
 * someone who may only watch, so a page cannot talk by changing this file.
 * Talk goes the way the home says when the live view starts (`talk`):
 *   "webrtc"  the microphone is a WebRTC track to the camera;
 *   "stream"  (Reolink, also behind an NVR) the microphone goes to the home as 16 kHz
 *             PCM over a WebSocket (intercom-mic.js), and the home passes it on over
 *             Reolink's own connection. The WebRTC offer then only receives sound.
 * Server text reaches the screen through textContent only. */
'use strict';

(() => {
  const START_WAIT_MS = 10000;   // no picture by then: back to the still picture
  const FAST_POLL_MS = 1000;     // while connecting, collect the camera's candidates quickly
  const STOP_WAIT_MS = 4000;     // after Stop talking, the home plays what it has, then closes the socket
  const HERE = (document.currentScript && document.currentScript.src) ? new URL('.', document.currentScript.src).href : '/xenia-static/';
  const MIC = { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 };

  const CSS = `
.snapbox [hidden], .ic-ring [hidden] { display: none !important; }
.ic-video { display: block; width: 100%; border-radius: calc(var(--radius, 22px) - 6px); background: #000; aspect-ratio: 16 / 9; object-fit: contain; }
.ic-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.ic-row .btn { flex: 1 1 auto; }
.ic-row .btn.on { background: var(--accent-soft, #dcefe9); border-color: var(--accent, #2e7d6b); color: var(--accent, #2e7d6b); }
.ic-row .btn.talking { background: var(--alert, #c2443a); border-color: var(--alert, #c2443a); color: #fff; }
.ic-hint { font-size: 13px; color: var(--muted, #6b665d); margin-top: 6px; }
.ic-live-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--alert, #c2443a); margin-right: 6px; vertical-align: middle; }
.ic-ring { position: fixed; left: 50%; top: max(12px, env(safe-area-inset-top)); transform: translateX(-50%); z-index: 50;
  width: min(520px, calc(100% - 32px)); background: var(--surface, #fff); color: var(--text, #1f1d1a);
  border: 2px solid var(--attn, #c9711f); border-radius: var(--radius-s, 14px); box-shadow: var(--shadow, 0 8px 24px rgba(0,0,0,.15));
  padding: 14px 16px; display: flex; align-items: center; gap: 12px; }
.ic-ring[hidden] { display: none; }
.ic-ring-txt { flex: 1; min-width: 0; }
.ic-ring-title { font-weight: 650; font-size: 17px; }
.ic-ring-time { font-size: 13px; color: var(--muted, #6b665d); }
.ic-ring .btn { flex: none; }
`;

  const ctls = new Map();          // entity_id -> controller (kept across redraws of the page)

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
    if (document.getElementById('ic-style')) return;
    const s = document.createElement('style');
    s.id = 'ic-style';
    s.textContent = CSS;
    document.head.append(s);
  }

  async function post(helpers, path, body, keepalive) {
    const init = helpers.init('POST', body || {});
    if (keepalive) init.keepalive = true;
    let res;
    try { res = await fetch(helpers.url(path), init); } catch { return { net: true, status: 0, body: {} }; }
    let b = null;
    try { b = await res.json(); } catch { /* not JSON */ }
    return { net: false, status: res.status, body: b && typeof b === 'object' ? b : {} };
  }

  const sayOf = (r, fallback) => (typeof r.body.say === 'string' && r.body.say ? r.body.say : fallback);
  const canTalkHere = () => !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);

  // ------------------------------------------------------------ one camera
  function controller(eid) {
    const c = {
      eid, helpers: null, box: null, state: 'idle', sess: null, pc: null, audioTr: null, mic: null,
      talking: false, talkSent: false, queue: [], offered: false, poll: 0, startTimer: 0, missing: 0,
      talkWs: null, talkCtx: null,
    };
    c.video = h('video', { class: 'ic-video', playsinline: true, autoplay: true, muted: true, hidden: true,
      'aria-label': 'Live video' });
    c.video.muted = true;
    c.video.playsInline = true;
    c.liveBtn = h('button', { type: 'button', class: 'btn primary', text: 'Live', onclick: () => start(c) });
    c.soundBtn = h('button', { type: 'button', class: 'btn', text: 'Sound on', 'aria-pressed': 'false', onclick: () => sound(c) });
    c.talkBtn = h('button', { type: 'button', class: 'btn', text: 'Talk', 'aria-pressed': 'false', onclick: () => talk(c) });
    c.stopBtn = h('button', { type: 'button', class: 'btn', text: 'Stop', onclick: () => stop(c, true, '') });
    c.hint = h('p', { class: 'ic-hint', hidden: true });
    c.row = h('div', { class: 'ic-row', hidden: true }, c.soundBtn, c.talkBtn, c.stopBtn);
    return c;
  }

  function attach(c, box, helpers) {
    c.helpers = helpers;
    c.box = box;
    const row = box.querySelector('.snap-row');
    const img = helpers.img;
    if (row) row.insertBefore(c.liveBtn, row.lastChild); else box.append(c.liveBtn);
    box.insertBefore(c.video, img);
    box.append(c.row, c.hint);
    paint(c);
    if (c.state === 'live') { c.video.play().catch(() => {}); }
  }

  function note(c, text) {
    if (c.helpers && c.helpers.note) c.helpers.note.textContent = text;
  }

  function hint(c, text) {
    c.hint.textContent = text || '';
    c.hint.hidden = !text;
  }

  function paint(c) {
    const live = c.state === 'live' || c.state === 'starting';
    c.video.hidden = c.state !== 'live';
    if (c.helpers && c.helpers.img) c.helpers.img.hidden = c.state === 'live' || !c.helpers.img.src;
    c.liveBtn.hidden = live;
    c.row.hidden = c.state !== 'live';
    c.talkBtn.hidden = !(c.sess && c.sess.talk);
    c.soundBtn.textContent = c.video.muted ? 'Sound on' : 'Sound off';
    c.soundBtn.setAttribute('aria-pressed', String(!c.video.muted));
    c.soundBtn.classList.toggle('on', !c.video.muted);
    c.talkBtn.textContent = c.talking ? 'Stop talking' : 'Talk';
    c.talkBtn.setAttribute('aria-pressed', String(c.talking));
    c.talkBtn.classList.toggle('talking', c.talking);
    const again = c.box && c.box.querySelector('.snap-row .btn:not(.primary)');
    if (again) again.hidden = live;
  }

  async function start(c) {
    if (c.state === 'starting' || c.state === 'live') return;
    const helpers = c.helpers;
    hint(c, '');
    if (!window.RTCPeerConnection) { note(c, 'Live video does not work in this browser.'); return; }
    c.state = 'starting';
    c.liveBtn.textContent = 'Live';
    paint(c);
    note(c, 'Starting live view…');
    const r = await post(helpers, '/live', { entity_id: c.eid });
    if (c.state !== 'starting') return;
    if (r.net || r.status !== 200 || !r.body.ok) {
      c.state = 'idle';
      paint(c);
      note(c, r.net ? 'No connection.' : sayOf(r, 'Live view did not start.'));
      return;
    }
    c.sess = r.body;
    c.queue = [];
    c.offered = false;
    c.talkSent = false;
    let pc;
    try {
      pc = new RTCPeerConnection({ iceServers: Array.isArray(c.sess.ice_servers) ? c.sess.ice_servers : [] });
    } catch {
      return fail(c, 'Live video does not work in this browser. Showing a picture.');
    }
    c.pc = pc;
    pc.addTransceiver('video', { direction: 'recvonly' });
    // With talk, the microphone's place is set up now and filled when Talk is pressed
    // (replaceTrack: no new offer, which iPhone Safari handles well).
    // ("stream": the microphone goes another way, so this live view only receives sound.)
    c.audioTr = pc.addTransceiver('audio', { direction: c.sess.talk === 'webrtc' ? 'sendrecv' : 'recvonly' });
    const stream = new MediaStream();
    pc.ontrack = (ev) => {
      stream.addTrack(ev.track);
      if (c.video.srcObject !== stream) c.video.srcObject = stream;
      c.video.play().catch(() => {});
    };
    pc.onicecandidate = (ev) => {
      const cand = ev.candidate ? ev.candidate.toJSON() : { candidate: '' };
      if (!c.offered) { c.queue.push(cand); return; }
      sendCandidate(c, cand);
    };
    pc.onconnectionstatechange = () => {
      if (c.pc !== pc) return;
      const s = pc.connectionState;
      if (s === 'connected') connected(c);
      else if (s === 'failed') fail(c, c.state === 'live' ? 'Live view lost its connection.' : 'Live view did not start. Showing a picture.');
    };
    c.startTimer = setTimeout(() => {
      if (c.pc === pc && c.state === 'starting') fail(c, 'Live view did not start. Showing a picture.');
    }, START_WAIT_MS);
    try {
      await pc.setLocalDescription(await pc.createOffer());
    } catch {
      return fail(c, 'Live video does not work in this browser. Showing a picture.');
    }
    const r2 = await post(helpers, `/live/${encodeURIComponent(c.sess.session)}/offer`, { offer: pc.localDescription.sdp });
    if (c.pc !== pc) return;
    if (r2.net || r2.status !== 200 || !r2.body.ok || typeof r2.body.answer !== 'string') {
      return fail(c, (r2.net ? 'No connection.' : sayOf(r2, 'The camera did not start live video.')) + ' Showing a picture.', true);
    }
    try {
      await pc.setRemoteDescription({ type: 'answer', sdp: r2.body.answer });
    } catch {
      return fail(c, 'Live view did not start. Showing a picture.');
    }
    c.offered = true;
    addRemote(c, r2.body.candidates);
    for (const q of c.queue.splice(0)) sendCandidate(c, q);
    schedulePoll(c, FAST_POLL_MS);
  }

  function connected(c) {
    if (c.state !== 'starting') return;
    clearTimeout(c.startTimer);
    c.state = 'live';
    paint(c);
    note(c, '');
    const dot = h('span', { class: 'ic-live-dot', 'aria-hidden': 'true' });
    if (c.helpers && c.helpers.note) c.helpers.note.replaceChildren(dot, document.createTextNode('Live'));
    if (c.sess && c.sess.may_talk && !c.sess.talk) hint(c, 'This camera has no speaker to talk through.');
    else if (c.sess && c.sess.talk && !canTalkHere()) hint(c, 'Talking needs a secure (https) address.');
    schedulePoll(c, ((c.sess && c.sess.ping_s) || 20) * 1000);
  }

  function addRemote(c, list) {
    if (!c.pc || !Array.isArray(list)) return;
    for (const x of list) {
      if (!x || typeof x.candidate !== 'string' || !x.candidate) continue;
      const init = { candidate: x.candidate };
      if (typeof x.sdpMid === 'string') init.sdpMid = x.sdpMid;
      if (Number.isInteger(x.sdpMLineIndex)) init.sdpMLineIndex = x.sdpMLineIndex;
      if (init.sdpMid === undefined && init.sdpMLineIndex === undefined) init.sdpMLineIndex = 0;
      c.pc.addIceCandidate(init).catch(() => { /* one bad candidate is not fatal */ });
    }
  }

  function sendCandidate(c, cand) {
    if (!c.sess) return;
    post(c.helpers, `/live/${encodeURIComponent(c.sess.session)}/candidate`, { candidate: cand });
  }

  function schedulePoll(c, ms) {
    clearTimeout(c.poll);
    c.poll = setTimeout(() => alive(c), ms);
  }

  async function alive(c) {
    if (!c.sess || (c.state !== 'live' && c.state !== 'starting')) return;
    // The tile left the page (the share was redrawn without it, or ended): stop.
    if (!c.box || !c.box.isConnected) {
      c.missing += 1;
      if (c.missing >= 2) { stop(c, true, ''); return; }
    } else c.missing = 0;
    const sess = c.sess;
    const r = await post(c.helpers, `/live/${encodeURIComponent(sess.session)}/alive`, { talking: c.talking });   // every ping: the owner's person sensors show it
    if (c.sess !== sess) return;
    if (r.status === 200 && r.body.ok) {
      if (c.talking) c.talkSent = true;
      addRemote(c, r.body.candidates);
    } else if (!r.net) {
      return ended(c, r.body.live_code || r.body.code, sayOf(r, 'Live view ended.'));
    }
    schedulePoll(c, c.state === 'live' ? (sess.ping_s || 20) * 1000 : FAST_POLL_MS);
  }

  function teardown(c) {
    clearTimeout(c.poll);
    clearTimeout(c.startTimer);
    endStream(c, false);
    if (c.mic) { for (const t of c.mic.getTracks()) t.stop(); c.mic = null; }
    c.talking = false;
    if (c.pc) { try { c.pc.close(); } catch { /* closed */ } c.pc = null; }
    c.audioTr = null;
    c.video.srcObject = null;
    c.video.muted = true;
  }

  // Stopped here (Stop, or the tile went away). `sendClose`: tell the home at once.
  function stop(c, sendClose, text) {
    const sess = c.sess;
    teardown(c);
    c.sess = null;
    c.state = 'idle';
    c.liveBtn.textContent = 'Live';
    hint(c, '');
    paint(c);
    if (sess && sendClose && c.helpers) post(c.helpers, `/live/${encodeURIComponent(sess.session)}/close`, {}, true);
    if (c.helpers && c.box && c.box.isConnected && c.helpers.snap) c.helpers.snap();
    if (text) setTimeout(() => note(c, text), 0);
  }

  function fail(c, text, closed) {
    stop(c, !closed, '');
    note(c, text);
    setTimeout(() => { if (c.state === 'idle') note(c, text); }, 1500);   // after the picture's own note
  }

  // Ended by the home: the time limit, the owner, or the page went quiet.
  function ended(c, code, text) {
    stop(c, false, '');
    c.liveBtn.textContent = code === 'time_up' ? 'Keep watching' : 'Live';
    note(c, text || 'Live view ended.');
    setTimeout(() => { if (c.state === 'idle') note(c, text || 'Live view ended.'); }, 1500);
  }

  function sound(c) {
    c.video.muted = !c.video.muted;
    if (!c.video.muted) c.video.play().catch(() => {});
    paint(c);
  }

  async function talk(c) {
    if (c.sess && c.sess.talk === 'stream') return talkStream(c);
    if (!c.sess || !c.sess.talk || !c.audioTr) return;
    if (c.talking) {
      c.talking = false;
      try { await c.audioTr.sender.replaceTrack(null); } catch { /* closed */ }
      if (c.mic) { for (const t of c.mic.getTracks()) t.stop(); c.mic = null; }
      paint(c);
      alive(c);                       // ... and at once that it is off
      return;
    }
    if (!canTalkHere()) { hint(c, 'Talking needs a secure (https) address.'); return; }
    hint(c, '');
    try {
      c.mic = await navigator.mediaDevices.getUserMedia({ audio: MIC });
    } catch {
      hint(c, 'The microphone was not allowed. Allow it for this page and try again.');
      return;
    }
    if (!c.audioTr) { for (const t of c.mic.getTracks()) t.stop(); c.mic = null; return; }
    try {
      await c.audioTr.sender.replaceTrack(c.mic.getAudioTracks()[0]);
    } catch {
      for (const t of c.mic.getTracks()) t.stop();
      c.mic = null;
      hint(c, 'Talking did not start.');
      return;
    }
    c.talking = true;
    c.video.muted = false;            // to hear the answer
    c.video.play().catch(() => {});
    paint(c);
    alive(c);                         // the home hears at once that the microphone is on
  }

  // ------------------------------------------------------------ talk over the home ("stream")
  const stopTracks = (m) => { if (m) for (const t of m.getTracks()) t.stop(); };

  // Stops the microphone; `tell`: ask the home to play what it has and then close.
  function endStream(c, tell) {
    const ws = c.talkWs;
    c.talkWs = null;
    if (ws) {
      try {
        if (tell && ws.readyState === 1) {
          ws.send('stop');
          setTimeout(() => { try { ws.close(); } catch { /* closed */ } }, STOP_WAIT_MS);
        } else ws.close();
      } catch { /* closed */ }
    }
    if (c.talkCtx) { try { c.talkCtx.close(); } catch { /* closed */ } c.talkCtx = null; }
    if (c.sess && c.sess.talk === 'stream') { stopTracks(c.mic); c.mic = null; }
    if (c.talking && c.sess && c.sess.talk === 'stream') { c.talking = false; paint(c); }
  }

  async function micGraph(ctx, mic) {
    let src;
    try {
      src = ctx.createMediaStreamSource(mic);
    } catch {
      // Firefox will not mix a 16 kHz context with a 48 kHz microphone: resample in the worklet.
      try { ctx.close(); } catch { /* closed */ }
      ctx = new AudioContext();
      src = ctx.createMediaStreamSource(mic);
    }
    await ctx.audioWorklet.addModule(HERE + 'intercom-mic.js');
    const node = new AudioWorkletNode(ctx, 'xenia-mic', { processorOptions: { rate: 16000 }, numberOfInputs: 1,
      numberOfOutputs: 1, channelCount: 1 });
    const mute = ctx.createGain();
    mute.gain.value = 0;
    src.connect(node);
    node.connect(mute).connect(ctx.destination);   // some browsers only run a node that reaches the speakers
    if (ctx.state === 'suspended') await ctx.resume();
    return { ctx, node };
  }

  async function talkStream(c) {
    if (c.talking) { endStream(c, true); return; }
    if (!canTalkHere()) { hint(c, 'Talking needs a secure (https) address.'); return; }
    if (!window.AudioWorkletNode || !window.WebSocket || !window.AudioContext) {
      hint(c, 'Talking does not work in this browser.');
      return;
    }
    hint(c, '');
    const sess = c.sess;
    // Made inside the tap, so iPhone Safari lets it run.
    let ctx;
    try { ctx = new AudioContext({ sampleRate: 16000 }); } catch { ctx = new AudioContext(); }
    c.talkCtx = ctx;
    c.talking = true;
    paint(c);
    const gone = () => c.sess !== sess || !c.talking;
    let mic;
    try {
      mic = await navigator.mediaDevices.getUserMedia({ audio: MIC });
    } catch {
      endStream(c, false);
      hint(c, 'The microphone was not allowed. Allow it for this page and try again.');
      return;
    }
    if (gone()) { stopTracks(mic); return; }
    c.mic = mic;
    const r = await post(c.helpers, `/live/${encodeURIComponent(sess.session)}/talk`, {});
    if (gone()) return;
    if (r.status !== 200 || !r.body.ok || typeof r.body.ticket !== 'string') {
      endStream(c, false);
      hint(c, r.net ? 'No connection.' : sayOf(r, 'Talking did not start.'));
      return;
    }
    let graph;
    try {
      graph = await micGraph(ctx, mic);
    } catch {
      endStream(c, false);
      hint(c, 'Talking does not work in this browser.');
      return;
    }
    if (gone()) { try { graph.ctx.close(); } catch { /* closed */ } return; }
    c.talkCtx = graph.ctx;
    const u = new URL(c.helpers.url(`/live/${encodeURIComponent(sess.session)}/talk`), location.href);
    u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(u.href);
    ws.binaryType = 'arraybuffer';
    c.talkWs = ws;
    ws.onopen = () => ws.send(JSON.stringify({ ticket: r.body.ticket }));
    graph.node.port.onmessage = (ev) => {
      // Behind by more than about a second (a slow network): drop rather than pile up.
      if (c.talkWs === ws && ws.readyState === 1 && ws.bufferedAmount < 32000) ws.send(ev.data);
    };
    ws.onmessage = (ev) => {
      if (c.talkWs !== ws || typeof ev.data !== 'string') return;
      let m = null;
      try { m = JSON.parse(ev.data); } catch { return; }
      if (m && m.type === 'end') {
        endStream(c, false);
        if (m.code && m.code !== 'stopped' && typeof m.say === 'string' && m.say) hint(c, m.say);
      }
    };
    ws.onclose = () => { if (c.talkWs === ws) endStream(c, false); };
    c.video.muted = false;            // to hear the answer
    c.video.play().catch(() => {});
    paint(c);
    if (!c.talkSent) alive(c);        // the home writes that the microphone was used
  }

  // ------------------------------------------------------------ the doorbell
  let ringEl = null;
  let ringTimer = 0;

  function ring(data) {
    const eid = data && typeof data.entity_id === 'string' ? data.entity_id : '';
    if (!ringEl) {
      ringEl = h('div', { class: 'ic-ring', role: 'alert', hidden: true });
      document.body.append(ringEl);
    }
    const when = data && data.at ? new Date(data.at) : new Date();
    const c = ctls.get(eid);
    const watch = h('button', { type: 'button', class: 'btn primary', text: 'Watch live', onclick: () => {
      hideRing();
      if (!c) return;
      if (c.box && c.box.scrollIntoView) c.box.scrollIntoView({ behavior: 'smooth', block: 'center' });
      start(c);
    } });
    const close = h('button', { type: 'button', class: 'btn', text: 'Close', onclick: hideRing });
    ringEl.replaceChildren(
      h('div', { class: 'ic-ring-txt' },
        h('div', { class: 'ic-ring-title', text: 'Someone is at the door' }),
        h('div', { class: 'ic-ring-time', text: when.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) })),
      c && c.box && c.box.isConnected && c.state !== 'live' ? watch : null, close);
    ringEl.hidden = false;
    if (navigator.vibrate) { try { navigator.vibrate([200, 100, 200]); } catch { /* not allowed */ } }
    clearTimeout(ringTimer);
    ringTimer = setTimeout(hideRing, 120000);
  }

  function hideRing() {
    clearTimeout(ringTimer);
    if (ringEl) ringEl.hidden = true;
  }

  // ------------------------------------------------------------ the hooks
  window.XeniaIntercom = {
    camera(eid, box, helpers) {
      const e = helpers && helpers.ent ? helpers.ent() : null;
      if (!e || (e.access !== 'watch' && e.access !== 'talk')) {
        const old = ctls.get(eid);
        if (old) { stop(old, true, ''); ctls.delete(eid); }
        return;
      }
      addStyle();
      let c = ctls.get(eid);
      if (!c) { c = controller(eid); ctls.set(eid, c); }
      attach(c, box, helpers);
    },
    // push-seam: a tapped doorbell notification (push.js) opens live view of that camera.
    cameras() { return [...ctls.keys()]; },
    watch(eid) {
      const c = ctls.get(eid);
      if (!c || !c.box || !c.box.isConnected) return false;
      hideRing();
      if (c.box.scrollIntoView) c.box.scrollIntoView({ block: 'center' });
      start(c);
      return true;
    },
    event(name, data) {
      if (name === 'ring') { ring(data); return true; }
      if (name === 'live_end') {
        for (const c of ctls.values()) {
          if (c.sess && data && c.sess.public === data.session) ended(c, data.code, typeof data.say === 'string' ? data.say : '');
        }
        return true;
      }
      if (name === 'end') {
        for (const c of ctls.values()) if (c.sess) stop(c, false, '');
        hideRing();
      }
      return false;
    },
  };

  // Leaving the page closes live views at once instead of after 45 s of silence.
  window.addEventListener('pagehide', () => {
    for (const c of ctls.values()) if (c.sess) stop(c, true, '');
  });
})();
