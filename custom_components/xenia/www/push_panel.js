/* Xenia panel: a share's notifications. Loaded on demand by panel.js (push-seam).
 *   pushBox(panel, share) -> element   the box under a share's card
 * Shows how many devices have notifications on (per person, never an address),
 * the owner's alerts (a device in the share + a condition + when + optional
 * words), and "Send a test". Everything goes through xenia/push_* commands. */

const state = new Map();   // share id -> { info, err, note, draft }

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "value") e.value = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    e.appendChild(typeof kid === "string" ? document.createTextNode(kid) : kid);
  }
  return e;
}

const AFTER_SAY = { 0: "right away", 300: "after 5 min", 900: "after 15 min", 3600: "after 1 hour" };
// panel.js's own errText (it never answers "[object Object]"); the fallback is for a panel.js
// older than this file, which never ships together with it but costs nothing to guard.
const errText = (e) => (globalThis.__xeniaErrText ? globalThis.__xeniaErrText(e)
  : (e && typeof e.message === "string" && e.message) || "Something went wrong. Details are in the Home Assistant log.");

function devicesLine(info) {
  const d = info.devices || [];
  if (!d.length) return "No device has notifications on yet. Holders turn them on with Notify me on the page.";
  const parts = d.map((x) => `${x.who || "Without sign-in"}: ${x.devices === 1 ? "1 device" : `${x.devices} devices`}`);
  return `On for ${parts.join(" · ")}.`;
}

function ruleLine(info, r) {
  const c = (info.choices || []).find((x) => x.entity_id === r.entity_id);
  const name = c ? c.name : "A device";
  const bits = [name, (info.conditions || {})[r.when] || r.when];
  if (r.after) bits.push(AFTER_SAY[r.after] || "");
  return bits.join(" · ") + (r.text ? ` · “${r.text}”` : "");
}

async function load(panel, s, box) {
  const st = state.get(s.id) || {};
  state.set(s.id, st);
  try {
    st.info = await panel._ws({ type: "xenia/push_info", share_id: s.id });
    st.err = "";
  } catch (e) {
    st.err = errText(e);
  }
  fill(panel, s, box);
}

async function save(panel, s, box, rules) {
  const st = state.get(s.id);
  try {
    st.info = await panel._ws({ type: "xenia/push_rules", share_id: s.id, rules });
    st.err = "";
    st.draft = null;
  } catch (e) {
    st.err = errText(e);
  }
  fill(panel, s, box);
}

function fill(panel, s, box) {
  const st = state.get(s.id) || {};
  const info = st.info;
  const kids = [el("b", { text: "Notifications" })];
  if (!info) {
    kids.push(el("div", { class: st.err ? "failure" : "muted", text: st.err || "Loading…" }));
    box.replaceChildren(...kids);
    return;
  }
  if (!info.allowed) {
    kids.push(el("p", { class: "muted small", text: "A public link has no notifications." }));
    box.replaceChildren(...kids);
    return;
  }
  kids.push(el("p", { class: "muted small", text: devicesLine(info) }));
  kids.push(el("p", { class: "muted small", text: "They get the doorbell (when this share can watch that door live), the alerts below, and a reminder an hour before the share ends." }));

  const rules = info.rules || [];
  const ul = el("ul", { class: "plist" });
  for (const r of rules) {
    ul.appendChild(el("li", null, el("div", { class: "who", text: ruleLine(info, r) }),
      el("button", { class: "btn danger", text: "Remove", "data-fk": `${s.id}:pushrm:${r.id}`,
        onclick: () => save(panel, s, box, rules.filter((x) => x.id !== r.id)) })));
  }
  if (rules.length) kids.push(ul);

  const choices = info.choices || [];
  if (!choices.length) {
    kids.push(el("p", { class: "muted small", text: "Nothing in this share can raise an alert (lights, switches, doors, locks, alarms can)." }));
  } else if (rules.length < 10) {
    const draft = st.draft || (st.draft = { entity_id: choices[0].entity_id, when: choices[0].when[0], after: 0, text: "" });
    const cur = choices.find((c) => c.entity_id === draft.entity_id) || choices[0];
    if (!cur.when.includes(draft.when)) draft.when = cur.when[0];
    const devSel = el("select", { "aria-label": "Device", style: "flex: 0 1 auto; width: auto; max-width: 100%", "data-fk": `${s.id}:pushdev`,
      onchange: (ev) => { draft.entity_id = ev.target.value; fill(panel, s, box); } },
    choices.map((c) => el("option", { value: c.entity_id, text: c.name, selected: c.entity_id === draft.entity_id })));
    const whenSel = el("select", { "aria-label": "Condition", style: "flex: 0 1 auto; width: auto; max-width: 100%", "data-fk": `${s.id}:pushwhen`,
      onchange: (ev) => { draft.when = ev.target.value; fill(panel, s, box); } },
    cur.when.map((w) => el("option", { value: w, text: (info.conditions || {})[w] || w, selected: w === draft.when })));
    const afterSel = draft.when === "alarm" ? null : el("select", { "aria-label": "When to tell", style: "flex: 0 1 auto; width: auto; max-width: 100%", "data-fk": `${s.id}:pushafter`,
      onchange: (ev) => { draft.after = Number(ev.target.value); } },
    (info.afters || [0]).map((a) => el("option", { value: String(a), text: AFTER_SAY[a] || `${a} s`, selected: a === draft.after })));
    const textIn = el("input", { type: "text", maxlength: "80", value: draft.text, placeholder: "Text (optional), e.g. Garage left open",
      "aria-label": "Text of the notification (optional)", "data-fk": `${s.id}:pushtext`,
      oninput: (ev) => { draft.text = ev.target.value; } });
    const add = el("button", { class: "btn", text: "Add alert", "data-fk": `${s.id}:pushadd`,
      onclick: () => save(panel, s, box, [...rules, { entity_id: draft.entity_id, when: draft.when,
        after: draft.when === "alarm" ? 0 : draft.after, text: draft.text.trim() || null }]) });
    kids.push(el("div", { class: "addrow" }, devSel, whenSel, afterSel, textIn, add));
  }
  const test = el("button", { class: "btn", text: "Send a test", "data-fk": `${s.id}:pushtest` });
  test.addEventListener("click", async () => {
    test.disabled = true;
    try {
      const r = await panel._ws({ type: "xenia/push_test", share_id: s.id });
      st.note = r.queued ? `Test sent to ${r.queued === 1 ? "1 device" : `${r.queued} devices`}.` : "No device can be told right now.";
    } catch (e) {
      st.note = errText(e);
    }
    fill(panel, s, box);
  });
  kids.push(el("div", { class: "addrow" }, test, st.note ? el("span", { class: "muted small", text: st.note }) : null));
  if (st.err) kids.push(el("div", { class: "failure", role: "alert", text: st.err }));
  box.replaceChildren(...kids);
}

export function pushBox(panel, s) {
  const box = el("div", { class: "ledger push" });
  const st = state.get(s.id);
  fill(panel, s, box);
  if (!st || !st.info || Date.now() - (st.at || 0) > 30000) {
    state.set(s.id, Object.assign(st || {}, { at: Date.now() }));
    load(panel, s, box);
  }
  return box;
}
