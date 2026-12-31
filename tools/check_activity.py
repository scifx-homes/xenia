"""The Activity tab's server side, without a running home.

    python tools/check_activity.py

A real ScifxHome in a temp folder, history written across several months:
paging back across month files with a cursor, every filter, search (over the
sentence, never the raw line), the chain check (incremental, intact, broken at the
exact line, a bad pruning line), pruning (whole months, signed and chained, still
verifiable), the CSV (escaping, formula injection), needs attention (and dismissing),
the vocabulary against every kind the code logs (this tree and the branches beside
it), and docs/EVENTS.md against the vocabulary.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from custom_components.xenia import activity as A  # noqa: E402
from custom_components.xenia import recovery as R  # noqa: E402
from custom_components.xenia.scifx_home import ScifxHome, canonical  # noqa: E402

results: list[tuple[str, bool]] = []


def ck(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)[:300]))


def ts(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


NAMES = A.Names(shares={"s-sit": "Weekend sitter", "s-door": "Front door"},
                people={"p-sam": ("s-sit", "Sam"), "p-riley": ("s-door", "Riley"), "p-jordan": ("s-door", "Jordan")},
                entities={"lock.front": "Front door lock", "light.hall": "Hall light",
                          "camera.front": "Front door camera", "media_player.kitchen": "Kitchen speaker"},
                homes={"jordan7qqqqqqqqqqqqqqqqqqqqqqqqq": "Jordan's home"}, me="meqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq")


def make_home(root: str) -> tuple[ScifxHome, Ed25519PrivateKey]:
    k0, n1 = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    events = [R.inception(k0, R.pub_of(n1))]
    st = R.verify_log(events)
    h = ScifxHome(root, k0, R.pub_of(k0), st.authority, owner="Test home", events=events)
    return h, k0


def month_rows() -> list[dict]:
    """About 300 lines over Sep, Oct, Nov and Dec 2026."""
    rows = []
    t = ts("2026-09-20T08:00:00Z")
    i = 0
    while t < ts("2026-12-03T20:00:00Z"):
        k = i % 10
        if k == 0:
            rows.append({"at": iso(t), "what": "open", "share": "s-sit", "who": "Sam", "src": "10.1.2.3"})
        elif k == 1:
            rows.append({"at": iso(t), "what": "act", "share": "s-sit", "who": "Sam", "entity": "light.hall",
                         "action": "turn_on", "src": "10.1.2.3"})
        elif k == 2:
            rows.append({"at": iso(t), "what": "refused", "share": "s-door", "who": "Riley", "code": "outside_window",
                         "src": "10.9.9.9"})
        elif k == 3:
            rows.append({"at": iso(t), "what": "live_end", "share": "s-door", "who": "Sam", "entity": "camera.front",
                         "seconds": 42, "talked": True, "why": "closed"})
        elif k == 4:
            rows.append({"at": iso(t), "what": "announce", "share": "s-door", "who": "Jordan", "kind": "text",
                         "to": ["media_player.kitchen"], "sent": 1, "src": "10.1.2.4"})
        elif k == 5:
            rows.append({"at": iso(t), "what": "act", "share": "s-door", "who": "Jordan", "entity": "lock.front",
                         "action": "unlock", "home": "jordan7qqqqqqqqqqqqqqqqqqqqqqqqq", "by": "Jordan"})
        elif k == 6:
            rows.append({"at": iso(t), "what": "push", "share": "s-door", "kind": "ring", "devices": 2})
        elif k == 7:
            rows.append({"at": iso(t), "what": "edited", "share": "s-sit", "changed": "until"})
        elif k == 8:
            rows.append({"at": iso(t), "what": "home_pinned", "share": "s-door", "home": "jordan7qqqqqqqqqqqqqqqqqqqqqqqqq",
                         "name": "Jordan's home", "src": "10.5.5.5"})
        else:
            rows.append({"at": iso(t), "what": "teleported", "share": "s-sit", "who": "Sam"})   # a kind nobody knows
        t += 6 * 3600
        i += 1
    return rows


def all_pages(h, flt, limit=7, max_scan=40):
    seen, cur, calls = [], None, 0
    while True:
        calls += 1
        page = A.query(h, NAMES, flt, cur, limit, max_scan)
        seen += page["entries"]
        cur = page["cursor"]
        if not page["more"] or calls > 2000:
            break
    return seen, calls


def same_names():
    """Two people of one name on one share, and a share that is gone: the line's own person id
    and label tell them apart and keep the name."""
    print("\n2b. Person ids and share labels on the line")
    d = tempfile.mkdtemp()
    try:
        h, _ = make_home(os.path.join(d, "scifx"))
        names = A.Names(shares={"s-two": "Two Sams"},
                        people={"p-sam1": ("s-two", "Sam"), "p-sam2": ("s-two", "Sam")})
        t = ts("2026-12-02T10:00:00Z")
        h.append_history([
            {"at": iso(t), "what": "open", "share": "s-two", "label": "Two Sams", "who": "Sam", "pid": "p-sam1"},
            {"at": iso(t + 60), "what": "open", "share": "s-two", "label": "Two Sams", "who": "Sam", "pid": "p-sam2"},
            {"at": iso(t + 120), "what": "act", "share": "s-two", "label": "Two Sams", "who": "Sam", "pid": "p-sam2",
             "entity": "light.hall", "action": "turn_on"},
            {"at": iso(t + 180), "what": "open", "share": "s-gone", "label": "Old weekend", "who": "Riley",
             "pid": "p-riley-old"}])
        one = A.query(h, names, A.Filter.make(names, person="p-sam1"), None, 50, 500)["entries"]
        two = A.query(h, names, A.Filter.make(names, person="p-sam2"), None, 50, 500)["entries"]
        ck("the first Sam: only her line", len(one) == 1 and one[0]["person"]["id"] == "p-sam1", one)
        ck("the second Sam: only his two", len(two) == 2 and all(e["person"]["id"] == "p-sam2" for e in two), two)
        gone = A.query(h, names, A.Filter.make(names), None, 50, 500)["entries"]
        g = next(e for e in gone if e["share"]["id"] == "s-gone")
        ck("a removed share keeps its name from the line", g["share"]["label"] == "Old weekend"
           and "Old weekend" in g["say"], g)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    with open(os.path.join(ROOT, "custom_components", "xenia", "store.py"), encoding="utf-8") as fh:
        src = fh.read()
    ck("every history line of a share gets the share's label (store.log)", 'row["label"] = _cap(s.label)' in src)
    import glob
    bad = []
    for f in glob.glob(os.path.join(ROOT, "custom_components", "xenia", "*.py")):
        txt = open(f, encoding="utf-8").read()
        for m in re.finditer(r"\.(?:log|note)\((?:[^()]|\([^()]*\))*\)", txt):
            call = m.group(0)
            if re.search(r"\bwho=", call) and "pid=" not in call:
                bad.append((os.path.basename(f), call[:80]))
    ck("every history line about a person carries the person's id next to the name", not bad, bad[:3])


def paging(h, rows):
    print("\n1. Paging back across month files")
    files = [f for f, _ in h.history_files()]
    ck("history spans four month files", files == ["2026-09.jsonl", "2026-10.jsonl", "2026-11.jsonl",
                                                    "2026-12.jsonl"], files)
    got, calls = all_pages(h, A.Filter())
    ck("every line comes back once, newest first", [e["raw"]["n"] for e in got] == list(range(len(rows), 0, -1)),
       [e["raw"]["n"] for e in got][:10])
    ck("bounded: many calls of at most 40 lines each", calls >= len(rows) // 40, calls)
    first = A.query(h, NAMES, A.Filter(), None, 5)
    ck("first page: the 5 newest, with a cursor", len(first["entries"]) == 5 and first["more"]
       and re.match(r"^2026-12:\d+$", first["cursor"] or ""), first["cursor"])
    nxt = A.query(h, NAMES, A.Filter(), first["cursor"], 5)
    ck("the next page goes on where it stopped",
       [e["raw"]["n"] for e in nxt["entries"]] == list(range(len(rows) - 5, len(rows) - 10, -1)))
    e = first["entries"][0]
    ck("stable shape", set(e) >= {"pos", "time", "kind", "group", "say", "share", "person", "device", "outcome",
                                  "reason", "source", "raw"}, sorted(e))
    cap = A.query(h, NAMES, A.Filter.make(NAMES, groups=["alerts"]), None, 50, 30)
    ck("a filter matching nothing still stops after the scan cap, with a cursor",
       cap["entries"] == [] and cap["more"] and cap["scanned"] == 30, cap)


def filters(h, rows):
    print("\n2. Filters and search")
    got, _ = all_pages(h, A.Filter.make(NAMES, share="s-sit"), 50, 500)
    ck("share", got and all(e["share"]["id"] == "s-sit" for e in got) and
       len(got) == sum(1 for r in rows if r["share"] == "s-sit"))
    got, _ = all_pages(h, A.Filter.make(NAMES, person="p-riley"), 50, 500)
    ck("person (by id: that share, that name)", got and all(e["person"]["name"] == "Riley" for e in got) and
       all(e["person"]["id"] == "p-riley" for e in got))
    got, _ = all_pages(h, A.Filter.make(NAMES, groups=["live", "announce"]), 50, 500)
    ck("kinds by group", got and {e["kind"] for e in got} == {"live_end", "announce"}, {e["kind"] for e in got})
    got, _ = all_pages(h, A.Filter.make(NAMES, groups=["refused"]), 50, 500)
    ck("refused group", got and all(e["outcome"] == "refused" for e in got))
    s, t = ts("2026-10-01T00:00:00Z"), ts("2026-11-01T00:00:00Z")
    got, calls = all_pages(h, A.Filter.make(NAMES, start=s, end=t), 50, 500)
    ck("date range: only October", got and all(e["time"].startswith("2026-10") for e in got) and
       len(got) == sum(1 for r in rows if r["at"].startswith("2026-10")), len(got))
    got, _ = all_pages(h, A.Filter.make(NAMES, q="talked front door"), 50, 500)
    ck("search over the sentence", got and all("talked at Front door camera" in e["say"] for e in got)
       and len(got) == sum(1 for r in rows if r["what"] == "live_end"))
    got, _ = all_pages(h, A.Filter.make(NAMES, q="kitchen"), 50, 500)
    ck("search finds the device name", got and all(e["kind"] == "announce" for e in got))
    got, _ = all_pages(h, A.Filter.make(NAMES, q="10.1.2.3"), 50, 500)
    ck("search never looks in the raw line (addresses)", got == [], len(got))
    got, _ = all_pages(h, A.Filter.make(NAMES, person="p-nobody"), 50, 500)
    ck("an unknown person matches nothing", got == [])
    one = A.query(h, NAMES, A.Filter.make(NAMES, share="s-door", groups=["actions"], q="asked to unlock"), None, 3)
    ck("filters combine", one["entries"] and all(e["kind"] == "act" and e["source"] == "home" for e in one["entries"]))


def sentences():
    print("\n3. Sentences")
    say = lambda r: A.sentence(r, NAMES)[0]  # noqa: E731
    ck("talk", say({"what": "live_end", "share": "s-door", "who": "Sam", "entity": "camera.front", "seconds": 42,
                    "talked": True}) == "Sam talked at Front door camera for 42 s")
    ck("refused code, counted", say({"what": "count", "share": "s-sit", "of": "refused", "code": "bad_code",
                                     "times": 3}) == "Weekend sitter refused 3 requests: wrong code")
    ck("announce", say({"what": "announce", "share": "s-door", "who": "Jordan", "to": ["media_player.kitchen"]})
       == "Jordan announced on Kitchen speaker")
    ck("unknown kind still says something", say({"what": "laser_show", "share": "s-sit", "who": "Sam"})
       == "Sam: laser show (Weekend sitter)")
    e = A.entry("2026-12:0", {"what": "laser_show", "at": "2026-12-01T00:00:00Z"}, NAMES)
    ck("unknown kind: group other, outcome info", e["group"] == "other" and e["outcome"] == "info")
    ck("assistant source", A.source_of({"what": "act", "by": "Muse (assistant)", "src": "1.2.3.4"}) == "assistant")
    ck("home source", A.source_of({"what": "act", "home": "xqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq"}) == "home")
    ck("owner source", A.source_of({"what": "created"}) == "owner")
    ck("phone source", A.source_of({"what": "open", "src": "1.2.3.4"}) == "phone")
    ck("logbook says it with the same verb", A.logbook_message({"what": "act", "action": "unlock",
                                                                "label": "Front door"}) == "asked to unlock it via Front door")
    # Home Assistant accepting a command is not the device doing it (a cloud lock can stay locked).
    ck("an action is said as asked, never as done",
       say({"what": "act", "share": "s-door", "who": "Riley", "entity": "lock.front", "action": "unlock"})
       == "Riley asked to unlock Front door lock"
       and say({"what": "act", "share": "s-door", "who": "Riley", "entity": "lock.front", "action": "lock"})
       == "Riley asked to lock Front door lock"
       and say({"what": "act", "share": "s-door", "who": "Riley", "entity": "lock.front", "action": "open"})
       == "Riley asked to open Front door lock"
       and say({"what": "act", "share": "s-sit", "who": "Sam", "entity": "light.hall", "action": "turn_on"})
       == "Sam asked to turn on Hall light")
    ck("...every known action, and an unknown one",
       all(v.startswith("asked ") for v in A.ACT_VERBS.values())
       and say({"what": "act", "share": "s-sit", "who": "Sam", "entity": "light.hall", "action": "do_thing"})
       == "Sam asked for “do thing” on Hall light")
    ck("logbook: announce", A.logbook_message({"what": "announce", "label": "Kitchen"}) == "announced on it via Kitchen")


def code_again():
    """http.py ActView: the first step of "type your code again" (sent without a code) is
    not written as a refusal; a wrong code still is, and still counts."""
    print("\n3b. The code asked again (the act endpoint)")
    import asyncio
    from unittest import mock
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from custom_components.xenia import grant as G
    from custom_components.xenia import http as H
    from custom_components.xenia.const import DOMAIN

    share = G.Share(id="s-code", label="Front door", kind="any", secret_sha256="0" * 64, created=0.0,
                    entities=[G.Scoped("lock.front", "control", confirm=True)], auth=True)
    person = G.add_person(share, "Riley", "432198")
    guard = G.CodeGuard()
    hass = mock.MagicMock()
    hass.states.get = lambda eid: None
    hass.data = {DOMAIN: {"codes": guard}}
    app = web.Application()
    app["hass"] = hass
    st = mock.Mock()
    view = H.ActView()
    view._open = lambda request, share_id, *a, **k: (st, share, person)

    def post(body):
        tr = mock.Mock()
        tr.get_extra_info = lambda k, d=None: ("203.0.113.5", 4000) if k == "peername" else d
        req = make_mocked_request("POST", f"/api/scifx-share/{share.id}/act", app=app, transport=tr)
        with mock.patch.object(H, "_bound", lambda hass, share: None):
            r = asyncio.run(view.act(req, share.id, body))
        return r.status, json.loads(r.body)

    def refusals():
        return [c for c in st.note.call_args_list if c.args and c.args[0] == "refused"]

    status, body = post({"entity_id": "lock.front", "action": "unlock"})
    ck("no code sent: the page is asked for it (403 confirm)", status == 403 and body.get("code") == "confirm",
       (status, body))
    ck("...and that first step is not written as a refusal", refusals() == [], refusals())
    ck("...nor counted as a wrong code", guard.person == {} and guard.share == {}, (guard.person, guard.share))
    status, body = post({"entity_id": "lock.front", "action": "unlock", "confirm": "111111"})
    got = refusals()
    ck("a wrong code: still refused (403 confirm)", status == 403 and body.get("code") == "confirm", (status, body))
    ck("...written as a refusal, with who and where",
       len(got) == 1 and got[0].kwargs.get("code") == "confirm" and got[0].kwargs.get("who") == "Riley"
       and got[0].kwargs.get("entity") == "lock.front", got)
    ck("...and counted as a wrong code (per person and per share)",
       guard.person.get((share.id, person.id)) == 1 and len(guard.share.get(share.id, [])) == 1,
       (guard.person, guard.share))
    ck("the sentence for it says a wrong code was typed",
       A.sentence({"what": "refused", "share": "s-door", "who": "Riley", "entity": "lock.front", "code": "confirm"},
                  NAMES)[0] == "Riley was refused at Front door lock: a wrong code was typed")


def page_waits():
    """The phone page and the panel say an action as sent/asked, and the page waits for the device."""
    print("\n3c. The page waits for the device")
    www = os.path.join(ROOT, "custom_components", "xenia", "www")
    js = open(os.path.join(www, "share.js"), encoding="utf-8").read()
    panel = open(os.path.join(www, "panel.js"), encoding="utf-8").read()
    # the words are in i18n/en.json since the panel and the page became translatable
    words = json.dumps(json.load(open(os.path.join(www, "i18n", "en.json"), encoding="utf-8")), ensure_ascii=False)
    ck("share.js: after a lock, cover, valve or alarm action it says it was sent and waits",
       "Sent — waiting for {name}…" in words and 'tr("page.sent_waiting_for_name", { name })' in js and "const WAIT_MS = 30000;" in js
       and re.search(r"const ok = await act\(e\.entity_id, action, data\);[^}]*waitForDevice\(", js, re.S))
    ck("share.js: the expected states, for locks, covers and valves, and alarms",
       all(w in js for w in ("unlock: ['unlocked', 'unlocking', 'open', 'opening']", "lock: ['locked', 'locking']",
                             "open: ['open', 'opening'], close: ['closed', 'closing']",
                             "if (action === 'disarm') return ['disarmed'];", "[`armed_${action.slice(4)}`, 'arming']")))
    ck("share.js: the device's own state ends the wait (every update goes through applyEntity)",
       re.search(r"function applyEntity\(e, fromAct\) \{.*?S\.ents\.set\(e\.entity_id, e\);\s*deviceReported\(e\);", js, re.S))
    ck("share.js: after 30 s, a calm note",
       "hasn't reported back yet. It may be slow or offline." in words and "page.name_hasn_t_reported_back_yet" in js)
    verbs = re.search(r"const ACT_VERBS = lazy\(\(\) => \(\{(.*?)\}\)\);", panel, re.S).group(1)
    en = json.load(open(os.path.join(www, "i18n", "en.json"), encoding="utf-8"))
    said = [en.get(k.split(".")[0], {}).get(k.split(".", 1)[1], "") for k in re.findall(r'tr\("([^"]+)"\)', verbs)]
    ck("panel.js: a share's own log says actions as asked too",
       said and all(v.startswith("Asked to") for v in said), said)


def verify(root, h):
    print("\n4. The chain check")
    r = h.verify_chain()
    ck("intact", r["state"] == "intact" and r["first"] == 1, r)
    h._vstate.clear()
    steps = 0
    while True:
        steps += 1
        r = h.verify_chain(budget=4000)
        if r["state"] != "checking" or steps > 500:
            break
    ck("in steps under a small budget, then intact", steps > 3 and r["state"] == "intact", (steps, r["state"]))
    h.append_history([{"at": "2026-12-03T21:00:00Z", "what": "open", "share": "s-sit"}])
    r2 = h.verify_chain(budget=4000)
    ck("an appended line is checked on its own (cached by position)", r2["state"] == "intact" and
       r2["lines"] == r["lines"] + 1, (r2["lines"], r["lines"]))
    path = os.path.join(root, "history", "access", "2026-10.jsonl")
    orig = open(path, "rb").read()
    lines = orig.split(b"\n")
    bad = lines[:]
    bad[7] = bad[7].replace(b'"who":"Sam"', b'"who":"Pat"') if b'"who":"Sam"' in bad[7] else \
        bad[7].replace(b'"share":"', b'"share":"x')
    open(path, "wb").write(b"\n".join(bad))
    r = h.verify_chain()
    ck("a changed line: broken, at the line after it", r["state"] == "broken" and r["where"]["file"] ==
       "2026-10.jsonl" and r["where"]["line"] == 9 and r["where"]["at"], r.get("where"))
    ck("...said in words", "2026-10.jsonl" in r["says"] and "line 9" in r["says"], r["says"])
    bad = lines[:3] + lines[4:]
    open(path, "wb").write(b"\n".join(bad))
    r = h.verify_chain(full=True)
    ck("a removed line: broken where it was", r["state"] == "broken" and r["where"]["line"] == 4, r.get("where"))
    open(path, "wb").write(orig)
    r = h.verify_chain(full=True)
    ck("put back: intact again", r["state"] == "intact", r)
    ok, says = h.verify_history()
    ck("the manifest's check agrees", ok and says.endswith("chain intact"), says)


def prune(root, h):
    print("\n5. Pruning")
    before = h.verify_chain()
    total = before["lines"]
    row = h.prune_history("2026-11")
    files = [f for f, _ in h.history_files()]
    ck("whole months older than November are gone", files == ["2026-11.jsonl", "2026-12.jsonl"], files)
    ck("the pruned line names what it removed", row and row["through"] == "2026-10" and
       [x["file"] for x in row["removed"]] == ["2026-09.jsonl", "2026-10.jsonl"] and row.get("sig"))
    r = h.verify_chain(full=True)
    ck("still verifiable from there", r["state"] == "intact" and r["pruned_through"] == "2026-10" and r["first"] > 1,
       r)
    last = A.query(h, NAMES, A.Filter(), None, 1)["entries"][0]
    ck("the pruned line is in the activity, as an owner change", last["kind"] == "pruned" and
       last["group"] == "owner" and "2026-10" in last["say"], last["say"])
    h.refresh_manifest()
    man = json.load(open(os.path.join(root, "home.scifx"), encoding="utf-8"))
    says = man["history"]["streams"]["access"]["says"]
    ck("the manifest says it is intact and where it starts", "chain intact" in says and "pruned through 2026-10"
       in says, says)
    ck("nothing to prune twice", h.prune_history("2026-11") is None)
    # a forged pruning line (signed by another key) is caught
    p = os.path.join(root, "history", "access", "2026-12.jsonl")
    orig = open(p, "rb").read()
    rows = [json.loads(x) for x in orig.splitlines() if x.strip()]
    pr = next(x for x in rows if x["what"] == "pruned")
    forged = dict(pr)
    other = Ed25519PrivateKey.generate()
    body = {k: forged.get(k) for k in ("what", "through", "removed", "next", "kid")}
    import base64
    forged["sig"] = base64.urlsafe_b64encode(other.sign(b"scifx/history-pruned/1\x00" + canonical(body))) \
        .decode().rstrip("=")
    shutil.copy(p, p + ".bak")
    with open(p, "wb") as f:
        for x in orig.splitlines():
            if not x.strip():
                continue
            f.write((json.dumps(forged, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()
                     if json.loads(x).get("what") == "pruned" else x) + b"\n")
    r = h.verify_chain(full=True)
    ck("a pruning line with a signature not of this home: broken there", r["state"] == "broken" and
       "signature" in r["where"]["why"], r.get("where"))
    shutil.move(p + ".bak", p)
    ck("put back: intact", h.verify_chain(full=True)["state"] == "intact")
    # removing a month by hand (no pruning line for it) is caught
    nov = os.path.join(root, "history", "access", "2026-11.jsonl")
    keep = open(nov, "rb").read()
    os.remove(nov)
    r = h.verify_chain(full=True)
    ck("a month removed by hand: broken at the first line left", r["state"] == "broken" and
       r["where"]["file"] == "2026-12.jsonl" and r["where"]["line"] == 1 and "missing" in r["where"]["why"],
       r.get("where"))
    open(nov, "wb").write(keep)
    ck("put back: intact", h.verify_chain(full=True)["state"] == "intact")
    row2 = h.prune_history("2026-12")
    r = h.verify_chain(full=True)
    ck("pruned again: the newest pruning line anchors the start", row2 and r["state"] == "intact" and
       r["pruned_through"] == "2026-11", r)
    ck("keep_from: 12 months from Dec 2026 keeps from Jan 2026", A.keep_from(ts("2026-12-04T00:00:00Z"), 12)
       == "2026-01")
    ck("keep_from: 3 months keeps Oct, Nov, Dec", A.keep_from(ts("2026-12-04T00:00:00Z"), 3) == "2026-10")
    ck("keep_from: forever keeps everything", A.keep_from(ts("2026-12-04T00:00:00Z"), 0) is None)


def pruning_everything():
    print("\n6. Pruning when only one month is left, then writing on")
    d = tempfile.mkdtemp()
    try:
        h, _ = make_home(os.path.join(d, "scifx"))
        h.append_history([{"at": "2026-10-02T00:00:00Z", "what": "open", "share": "s"}])
        h.append_history([{"at": "2026-12-02T00:00:00Z", "what": "open", "share": "s"}])
        h.prune_history("2026-12")
        h.append_history([{"at": "2026-12-03T00:00:00Z", "what": "open", "share": "s"}])
        r = h.verify_chain(full=True)
        ck("intact, and lines written after it chain on", r["state"] == "intact" and r["last"] == 4, r)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def format_check():
    print("\n6b. The format's own check (check_scifx.py) after pruning")
    import subprocess
    d = tempfile.mkdtemp()
    try:
        root = os.path.join(d, "scifx")
        h, _ = make_home(root)
        h.put_structure([], [], [])
        h.append_history(month_rows())
        h.prune_history("2026-11")
        h.refresh_manifest()
        man = json.load(open(os.path.join(root, "home.scifx"), encoding="utf-8"))
        st = man["history"]["streams"]["access"]
        ck("the manifest names where the history starts and what was pruned",
           st.get("pruned_through") == "2026-10" and st.get("starts_at", 0) > 1, st)

        def run():
            out = subprocess.run([sys.executable, os.path.join(HERE, "check_scifx.py"), d], capture_output=True,
                                 text=True, encoding="utf-8", errors="replace",
                                 env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            return next((ln for ln in out.stdout.splitlines() if "history 'access'" in ln), out.stdout[-300:])
        got = run()
        ck("check_scifx accepts a pruned, signed history", got.strip().startswith("ok"), got)
        os.remove(os.path.join(root, "history", "access", "2026-11.jsonl"))
        got = run()
        ck("...and refuses a month removed by hand", got.strip().startswith("FAIL"), got)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def csv_checks():
    print("\n7. CSV")
    for v, want in (("=1+2", "'=1+2"), ("+33", "'+33"), ("-2", "'-2"), ("@SUM(A1)", "'@SUM(A1)"),
                    ("\tx", "'\tx"), ("Sam", "Sam"), (3, 3), (None, "")):
        ck(f"cell {v!r}", A.csv_cell(v) == want, A.csv_cell(v))
    e = A.entry("2026-12:0", {"what": "act", "at": "2026-12-01T10:00:00Z", "share": "s-sit",
                              "who": "=HYPERLINK(\"http://x\")", "entity": "light.hall", "action": "turn_on",
                              "n": 5}, NAMES)
    line = A.csv_row(e)
    back = next(csv.reader(io.StringIO(line)))
    ck("a row parses back to the columns", len(back) == len(A.CSV_COLUMNS), back)
    ck("a name that is a formula is defused", back[A.CSV_COLUMNS.index("person")].startswith("'="), back)
    ck("the sentence starting with it is defused too", back[A.CSV_COLUMNS.index("sentence")].startswith("'="))
    e2 = A.entry("2026-12:0", {"what": "renamed", "at": "2026-12-01T10:00:00Z", "share": "s-sit",
                               "old": 'Hall, "big"', "new": "Hall\nway"}, NAMES)
    back = next(csv.reader(io.StringIO(A.csv_row(e2))))
    ck("commas, quotes and newlines survive", 'Hall, "big"' in back[4] and "Hall\nway" in back[4], back[4])


def attention(root):
    print("\n8. Needs attention")
    d = tempfile.mkdtemp()
    try:
        h, _ = make_home(os.path.join(d, "scifx"))
        now = ts("2026-12-04T12:00:00Z")
        old = iso(now - 9 * 86400)
        rows = [{"at": old, "what": "codes_paused", "share": "s-door", "until": old}]     # too old
        for i in range(3):
            rows.append({"at": iso(now - 3600 * (5 - i)), "what": "refused", "share": "s-door", "who": "Riley",
                         "code": "outside_window"})
        rows += [{"at": iso(now - 7200), "what": "refused", "share": "s-sit", "code": "bad_code"},
                 {"at": iso(now - 7000), "what": "count", "share": "s-sit", "of": "refused", "code": "bad_code",
                  "times": 4, "since": iso(now - 9000)},
                 {"at": iso(now - 6000), "what": "codes_paused", "share": "s-sit", "until": iso(now - 5000)},
                 {"at": iso(now - 5000), "what": "refused", "share": "s-door", "code": "home_proof",
                  "home": "jordan7qqqqqqqqqqqqqqqqqqqqqqqqq"},
                 {"at": iso(now - 4000), "what": "home_rekeyed", "share": "s-door", "home": "jordan7qqqqqqqqqqqqqqqqqqqqqqqqq"},
                 {"at": iso(now - 3000), "what": "alert", "share": "s-door", "title": "Shared device used",
                  "message": "Jordan unlocked Front door lock"},
                 {"at": iso(now - 2000), "what": "refused", "share": "s-sit", "who": "Sam", "code": "view_only"}]
        h.append_history(rows)
        a = A.attention(h, NAMES, now)
        kinds = sorted(i["kind"] for i in a["items"])
        ck("lockout, repeated refusals, home proof, rekey, alert; old and one-off lines left out",
           kinds == ["alerts", "home_proofs", "lockouts", "refusals", "refusals", "rekeys"], kinds)
        riley = next(i for i in a["items"] if "Riley" in i["say"])
        ck("Riley's refusals summed in one sentence", riley["count"] == 3 and
           riley["say"] == "Riley's code was refused 3 times on Front door: outside their times", riley["say"])
        wrong = next(i for i in a["items"] if "Wrong codes" in i["say"])
        ck("counted refusals add up", wrong["count"] == 5, wrong)
        ck("counts at the top", a["counts"]["refusals"] == 8 and a["counts"]["lockouts"] == 1, a["counts"])
        dismissed = {riley["id"]: iso(now)}
        a2 = A.attention(h, NAMES, now, dismissed)
        ck("dismissed: gone", all(i["id"] != riley["id"] for i in a2["items"]))
        h.append_history([{"at": iso(now + 60), "what": "refused", "share": "s-door", "who": "Riley",
                           "code": "outside_window"}])
        a3 = A.attention(h, NAMES, now + 120, dismissed)
        ck("something new about it: back", any(i["id"] == riley["id"] for i in a3["items"]))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def logged_kinds() -> dict[str, set]:
    """Every kind the code logs, in this tree and in the feature worktrees beside it."""
    out: dict[str, set] = {}
    pat = re.compile(r"""\.(?:log|note)\(\s*(?:"([a-z_]+)"(?:\s+if\s+[^)]*?\s+else\s+"([a-z_]+)")?)""")
    trees = [ROOT] + [p for p in (ROOT + "-intercom", ROOT + "-push", ROOT + "-announce") if os.path.isdir(p)]
    for tree in trees:
        pkg = os.path.join(tree, "custom_components", "xenia")
        for dp, _, fs in os.walk(pkg):
            if "__pycache__" in dp:
                continue
            for f in fs:
                if not f.endswith(".py"):
                    continue
                src = open(os.path.join(dp, f), encoding="utf-8").read()
                for m in pat.finditer(src):
                    for k in m.groups():
                        if k:
                            out.setdefault(k, set()).add(os.path.basename(tree))
                for m in re.finditer(r'"what":\s*"([a-z_]+)"', src):
                    out.setdefault(m.group(1), set()).add(os.path.basename(tree))
    return out


def vocabulary():
    print("\n9. One vocabulary")
    kinds = logged_kinds()
    ck("found the kinds the code logs", len(kinds) > 40, len(kinds))
    missing = sorted(k for k in kinds if k not in A.KINDS and k != "count")
    ck("every logged kind (this tree and the three branches) has a group and a sentence", not missing, missing)
    for k in ("live", "live_end", "talk", "ring", "announce", "push", "push_on", "push_off", "push_rules",
              "alert", "pruned", "retention"):
        ck(f"'{k}' is in the vocabulary", k in A.KINDS)
    doc = open(os.path.join(ROOT, "docs", "EVENTS.md"), encoding="utf-8").read()
    rows = {m.group(1): (m.group(2), m.group(3)) for m in
            re.finditer(r"^\| `([a-z_]+(?: \([a-z]+\))?)` \| ([^|]+?) \| (.+?) \|$", doc, re.M)}
    voc = A.vocabulary()
    labels = dict(A.GROUPS)
    wrong = [k for k, g, s in voc if rows.get(k) != (labels[g], s)]
    ck("docs/EVENTS.md has every kind, its group and its sentence, exactly", not wrong,
       [(k, rows.get(k)) for k in wrong[:4]])
    ck("...and nothing the vocabulary does not have", set(rows) == {k for k, _, _ in voc},
       sorted(set(rows) ^ {k for k, _, _ in voc}))
    ck("every group has a name", all(g in labels for _, g, _ in voc))


def nothing_secret(root):
    print("\n10. Nothing secret")
    blob = ""
    for dp, _, fs in os.walk(os.path.join(root, "history")):
        for f in fs:
            blob += open(os.path.join(dp, f), encoding="utf-8").read()
    ck("no secret, session, code or key field in the history",
       not re.search(r'"(secret|secret_sha256|session|code_sha256|pass|ed25519|passphrase)"\s*:', blob))


def main() -> int:
    d = tempfile.mkdtemp()
    try:
        root = os.path.join(d, "scifx")
        h, _ = make_home(root)
        rows = month_rows()
        for i in range(0, len(rows), 25):
            h.append_history(rows[i:i + 25])
        paging(h, rows)
        filters(h, rows)
        same_names()
        sentences()
        code_again()
        page_waits()
        verify(root, h)
        prune(root, h)
        nothing_secret(root)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    pruning_everything()
    format_check()
    csv_checks()
    attention(None)
    vocabulary()
    ok = sum(1 for _, r in results if r)
    print(f"\n  {ok} of {len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
