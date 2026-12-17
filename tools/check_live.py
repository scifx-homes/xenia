"""After installing Xenia on a real home: checks that need no login and change nothing.

    python tools/check_live.py http://homeassistant.local:8123 /path/to/config

Reads the config folder (the Samba share) for the stored shares and the activity
history (scifx/history/access), and
asks the home's public Xenia routes. It sends ONE deliberately wrong key, which counts
1 of the 10 misses allowed per address in 10 minutes. It never reads a secret.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

results: list[bool] = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)))


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)


def main(base: str, cfg: str) -> int:
    base = base.rstrip("/")
    man = json.load(open(os.path.join(cfg, "custom_components", "xenia", "manifest.json"), encoding="utf-8"))
    print("Xenia on disk:", man["version"])

    print("\n1. Loaded by Home Assistant")
    pyc = os.path.join(cfg, "custom_components", "xenia", "__pycache__")
    ck("Home Assistant compiled the new code (it was loaded)", os.path.isdir(pyc) and
       any(n.startswith("grant.") for n in os.listdir(pyc)))
    ents = json.load(open(os.path.join(cfg, ".storage", "core.config_entries"), encoding="utf-8"))["data"]["entries"]
    mine = [e for e in ents if e["domain"] == "xenia"]
    ck("exactly one Xenia entry, named Xenia", [e["title"] for e in mine] == ["Xenia"], [e["title"] for e in mine])
    ck("and it is not disabled", all(not e.get("disabled_by") for e in mine))

    print("\n2. Shares kept")
    shares = json.load(open(os.path.join(cfg, ".storage", "xenia.shares"), encoding="utf-8"))["data"]["shares"]
    before_p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".dev", "backup",
                            "live-xenia.shares.before")
    if os.path.exists(before_p):
        before = {s["id"]: s for s in json.load(open(before_p, encoding="utf-8"))["data"]["shares"]}
        now = {s["id"]: s for s in shares}
        ck("every share from before is still there", set(before) <= set(now), set(before) - set(now))
        ck("each is signed as before",
           all(now[i].get("signature") == before[i].get("signature") for i in before if i in now))
        ck("no share became public or got limits by itself",
           all(not now[i].get("public") and not now[i].get("limits") for i in before if i in now))
    issues = json.load(open(os.path.join(cfg, ".storage", "repairs.issue_registry"), encoding="utf-8"))
    ck("no Xenia repair notices", not [i for i in issues["data"]["issues"] if i.get("domain") == "xenia"])

    print("\n3. Served by Home Assistant")
    st, body, _ = get(f"{base}/xenia-static/panel.js")
    ck("the new panel is served", st == 200 and "6 · History" in body, st)
    st, body, _ = get(f"{base}/xenia-static/share.js")
    ck("the new phone page script is served", st == 200 and "X-Scifx-Pass" in body, st)
    st, body, _ = get(f"{base}/xenia-static/strategy.js")
    ck("the Shared with me script is served", st == 200 and "xenia-share-info" in body, st)
    st, body, hdr = get(f"{base}/scifx-share/s-000000000000")
    ck("the phone page answers, locked down", st == 200 and "frame-ancestors 'none'" in
       hdr.get("Content-Security-Policy", ""), st)
    sid = shares[0]["id"] if shares else "s-000000000000"
    st, body, _ = get(f"{base}/api/scifx-share/{sid}/hello", {"X-Scifx-Key": "wrong-on-purpose"})
    ck("a wrong key is refused, saying nothing about the share", st == 404 and '"bad_secret"' in body
       and "label" not in body, (st, body[:120]))
    st, body, _ = get(f"{base}/api/scifx-share/{sid}/state")
    ck("no key at all is refused", st == 404, st)
    st, _, _ = get(f"{base}/api/scifx-share/{sid}/act")
    ck("act does not answer GET", st in (404, 405), st)

    print("\n4. Activity log")
    hist = os.path.join(cfg, "scifx", "history", "access")
    rows: list[dict] = []
    for name in sorted(n for n in os.listdir(hist) if n.endswith(".jsonl")) if os.path.isdir(hist) else []:
        with open(os.path.join(hist, name), encoding="utf-8") as f:
            rows += [json.loads(x) for x in f.read().splitlines() if x.strip()]
    rows = rows[-200:]
    ck("the wrong key above was logged as refused", any(r.get("what") == "refused" and r.get("code") == "bad_secret"
                                                        and r.get("share") == sid for r in rows[-20:]))
    ck("the log holds no secret", not any("secret" in r for r in rows))

    print("\n  %d of %d" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
